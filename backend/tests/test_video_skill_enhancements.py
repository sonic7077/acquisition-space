"""Tests for the 5 video generation skill adjustments:
1. Video cover references the current generic draft title.
2. Video cover art direction matches the selected animation scheme & variant.
3. Step typography renders crisply without blurry faux-bold or black-on-black stroke smear.
4. Owner manual (老板说明书) name & role are extracted and injected cleanly into video scenes.
5. LLM holistic script orchestration polishes jumbled/disputable wording before TTS narration.
"""
from __future__ import annotations

import os
import pytest

import base64
from io import BytesIO
import json
from pathlib import Path
import subprocess

import httpx
from PIL import Image

from backend.app import pixel_media, video_director
from backend.app.db import Record
from backend.app.integrations import video_covers
from backend.tests.test_pixel_media import env, short_draft
from scripts import lanshu_builtin, lanshu_runtime, pixel_video


SAMPLE_OWNER_MANUAL = """---
name: writer-test
description: "张总的老板说明书"
---
# 张总 · 老板说明书
## 我的12问
### 1. 你是谁？一句话介绍（年限、身份、做过多少案例）
从事家庭风险与保障规划 9 年的独立顾问，累计为 600+ 户家庭做过保单体检与方案配置。
### 2. 你的客户是谁？
30–45 岁已婚有娃的家庭支柱。
"""


def test_cover_prompt_references_generic_title_and_matches_animation_scheme():
    p_arcade = video_covers.cover_prompt(
        '竖向 3:4',
        '别拿一份报价乘以二',
        '爸妈五十五岁，家庭预算有限时应该先核对社保和体检报告。',
        media_type='video',
        reference_title='3913元给55岁爸妈怎么配医疗险',
        scheme='pixel',
        variant='arcade',
    )
    assert '3913元给55岁爸妈怎么配医疗险' in p_arcade
    assert '别拿一份报价乘以二' in p_arcade
    assert '街机闯关' in p_arcade
    assert '像素' in p_arcade

    p_chalk = video_covers.cover_prompt(
        '横向 4:3',
        '爸妈有糖尿病只能买防癌险吗',
        '先看体检报告和复查记录，再核对投保条件。',
        media_type='video',
        reference_title='爸妈有糖尿病只能买防癌险吗',
        scheme='lanshu',
        variant='chalkboard',
    )
    assert '爸妈有糖尿病只能买防癌险吗' in p_chalk
    assert '黑板报' in p_chalk
    assert '粉笔' in p_chalk

    p_notebook = video_covers.cover_prompt(
        '竖向 3:4',
        '医保报销顺序别弄错',
        '先走基本医保再核对商业医疗险免赔额。',
        media_type='video',
        reference_title='医保报销顺序别弄错',
        scheme='lanshu',
        variant='notebook',
    )
    assert '手帐' in p_notebook
    assert p_arcade != p_chalk and p_chalk != p_notebook


def test_extract_owner_persona_from_owner_manual_and_reject_placeholder():
    persona = video_director.extract_owner_persona('张总·老板说明书', SAMPLE_OWNER_MANUAL)
    assert persona is not None
    assert persona['name'] == '张总'
    assert persona['role']
    assert len(persona['role']) <= 16
    assert '顾问' in persona['role']
    assert persona['display'].startswith('张总 · ')

    # Placeholder manual should not leak placeholder text into video
    placeholder = video_director.extract_owner_persona(
        '老板说明书',
        '### 1. 你是谁？\n待核实，请替换为本人资料。',
    )
    assert placeholder is None

    # Explicit 所属行业 from 《老板说明书》 MUST take priority over verbose Q1 auto-filled intro
    with_industry = video_director.extract_owner_persona(
        '张总·老板说明书',
        '# 张总 · 老板说明书\n- 所属行业：保险经纪人\n### 1. 你是谁？\n深耕结节、养老金、医保方向的实战主理人。',
        industry='保险经纪人',
        fixed_name='张总',
    )
    assert with_industry is not None
    assert with_industry['name'] == '张总'
    assert with_industry['industry'] == '保险经纪人'
    assert with_industry['role'] == '保险经纪人'
    assert with_industry['display'] == '张总 · 保险经纪人'
    assert video_director.build_owner_outro_line(with_industry) == '我是张总，保险经纪人。'

    # Bare industry noun stays clean on badge and reads naturally in spoken outro
    bare_industry = video_director.extract_owner_persona(
        '李总·老板说明书',
        '# 李总 · 老板说明书\n- 所属行业：保险',
    )
    assert bare_industry is not None
    assert bare_industry['name'] == '李总'
    assert bare_industry['role'] == '保险'
    assert video_director.build_owner_outro_line(bare_industry) == '我是李总，专注保险。'


def test_resolve_owner_persona_strictly_uses_current_account_boss_manual(env):
    from sqlalchemy import select
    from backend.app.db import User
    app, admin, ip, users = env
    leader = users['leader']

    # Create a draft owned by leader, deliberately carrying an old/other-account owner_manual_integrated
    # plus a CRM customer doc in knowledge base
    with app.state.Session.begin() as db:
        leader_user = db.scalars(select(User).where(User.role == 'leader')).first()
        admin_user = db.scalars(select(User).where(User.role == 'admin')).first()
        other_manual = Record(
            kind='knowledge',
            ip_id=None,
            owner_id=admin_user.id,
            payload={
                'title': '热心市民李先生·老板说明书',
                'text': '# 热心市民李先生 · 老板说明书\n### 1. 你是谁？\n结节养老金医保实战主理人',
                'category_id': 'owner-manual',
                'status': 'verified',
            },
        )
        db.add(other_manual)
        leader_writer = Record(
            kind='writers',
            ip_id=None,
            owner_id=leader_user.id,
            payload={
                'name': '张总',
                'industry': '保险经纪人',
                'status': 'active',
                'is_default': True,
                'answers': ['深耕结节、养老金、医保方向的实战主理人'],
                'skill_text': '# 张总 · 老板说明书\n- 所属行业：保险经纪人\n### 1. 你是谁？\n深耕结节、养老金、医保方向的实战主理人',
            },
        )
        db.add(leader_writer)
        draft_row = Record(
            kind='drafts',
            ip_id=ip['id'],
            owner_id=leader_user.id,
            payload={
                'title': '重疾险责任拆解',
                'body': '逐项看清楚八笔赔付责任。',
                'skill': 'original-video-writer',
                'version': 1,
                'approved_version': 1,
                'status': 'approved',
                'owner_manual_integrated': {'id': other_manual.id, 'title': '热心市民李先生·老板说明书'},
            },
        )
        db.add(draft_row)
        db.flush()

        resolved = pixel_media._resolve_owner_persona_for_draft(db, leader_user, draft_row)
        assert resolved is not None
        assert resolved['name'] == '张总'
        assert resolved['industry'] == '保险经纪人'
        assert resolved['role'] == '保险经纪人'
        assert '热心市民' not in resolved['name']
        assert '实战主理人' not in resolved['role']


def test_orchestrate_video_script_polishes_jumbled_and_disputable_copy(env, monkeypatch):
    app, admin, _, _ = env
    assert admin.put('/api/settings', json={'model': {
        'enabled': True, 'base_url': 'https://llm.example/v1', 'model': 'gpt-test', 'api_key': 'secret',
    }}).is_success

    raw_body = (
        '爸妈五十五岁了买了这个保险百分百赔绝对没问题，'
        '体检报告先别看直接买，其实不对要先看体检报告再看既往症免责，'
        '不然到时候报不了白花钱。'
    )
    polished_expected = (
        '爸妈五十五岁配保险，不能听信“一定全赔”的说法。\n'
        '第一步先翻出近两年的体检报告和复查记录，把既往症核对清楚。\n'
        '第二步再对照条款里的健康告知和免责范围，确认符合条件再投保。'
    )

    captured = {}

    def fake_llm(app_arg, *, system_prompt, user_payload, **kwargs):
        captured['system'] = system_prompt
        captured['user'] = json.loads(user_payload)
        return json.dumps({
            'polished_body': polished_expected,
            'issues_fixed': ['修正语序错乱句', '移除“百分百赔/绝对没问题”等绝对化争议表达'],
            'persona_role': '9年家庭保障顾问',
        }, ensure_ascii=False)

    monkeypatch.setattr(video_director, '_call_director_llm', fake_llm)
    persona = video_director.extract_owner_persona('张总·老板说明书', SAMPLE_OWNER_MANUAL)
    res = video_director.orchestrate_video_script(
        app,
        title='爸妈配险先查体检',
        body=raw_body,
        generic_title='55岁爸妈医疗险怎么配',
        scheme='lanshu',
        variant='reasoning',
        owner_persona=persona,
    )
    assert res['applied'] is True
    assert res['body'] == polished_expected
    assert len(res['issues_fixed']) == 2
    assert res['persona']['name'] == '张总'
    # Fixed Boss Manual identity must NOT be overwritten by LLM-suggested persona_role
    assert res['persona']['role'] == persona['role']
    assert res['persona']['display'] == persona['display']
    assert captured['user']['generic_title'] == '55岁爸妈医疗险怎么配'

    # Guardrail: refusal or severely truncated output safely falls back to original body
    monkeypatch.setattr(
        video_director,
        '_call_director_llm',
        lambda *args, **kwargs: json.dumps({'polished_body': '抱歉，我无法修改此内容'}, ensure_ascii=False),
    )
    fallback = video_director.orchestrate_video_script(app, title='测试', body=raw_body)
    assert fallback['applied'] is False
    assert fallback['body'] == raw_body


def test_pixel_media_pipeline_runs_script_orchestration_persona_and_matched_covers(env, monkeypatch):
    app, admin, ip, _ = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'lanshu_runtime_ready', lambda: True)
    assert admin.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'minimax_tts': {'enabled': True, 'base_url': 'https://tts.example', 'api_key': 'tts-key', 'model': 'speech-02-hd'},
        'image_generation': {'enabled': True, 'base_url': 'https://images.example/v1', 'model': 'img-v1', 'api_key': 'img-key'},
        'model': {'enabled': True, 'base_url': 'https://llm.example/v1', 'model': 'llm-v1', 'api_key': 'llm-key'},
    }).is_success

    # Store verified 老板说明书 in knowledge base
    with app.state.Session.begin() as db:
        owner_doc = Record(
            kind='knowledge',
            ip_id=None,
            owner_id=None,
            payload={
                'title': '张总·老板说明书',
                'text': SAMPLE_OWNER_MANUAL,
                'category_id': 'owner-manual',
                'status': 'verified',
                'source': 'owner_profile',
            },
        )
        db.add(owner_doc)
        db.flush()
        owner_doc_id = owner_doc.id

    # Create parent generic draft + short-video derivative draft
    parent = short_draft(admin, ip)
    with app.state.Session.begin() as db:
        p_row = db.get(Record, parent['id'])
        p_row.payload = {
            **p_row.payload,
            'title': '通用母稿标题：55岁父母买医疗险先看这3步',
            'owner_manual_integrated': {'id': owner_doc_id, 'title': '张总·老板说明书'},
        }
        child = Record(
            kind='drafts',
            ip_id=ip['id'],
            owner_id=p_row.owner_id,
            payload={
                'title': '55岁父母配险短视频',
                'cover': '别再盲目买医疗险',
                'body': '原始存在错乱句的短视频文案，需要大模型先通读编排再配音生成视频。',
                'skill': 'original-video-writer',
                'version': 1,
                'approved_version': 1,
                'status': 'approved',
                'publish_derivative': True,
                'parent_draft_id': parent['id'],
                'root_draft_id': parent['id'],
            },
        )
        db.add(child)
        db.flush()
        child_id = child.id

    # Mock LLM orchestration
    polished_text = '五十五岁给父母挑医疗险，先按三个清晰步骤逐项核对，不花冤枉钱。'
    monkeypatch.setattr(
        video_director,
        '_call_director_llm',
        lambda *args, **kwargs: json.dumps({
            'polished_body': polished_text,
            'issues_fixed': ['理顺口播句式'],
            'persona_role': '9年家庭保障独立顾问',
        }, ensure_ascii=False),
    )

    seen_generate = {}

    def fake_generate(work, payload, stage, **kwargs):
        seen_generate['body'] = payload['body']
        seen_generate['raw_body'] = payload.get('raw_body')
        seen_generate['generic_title'] = payload.get('generic_title')
        seen_generate['owner_persona'] = payload.get('owner_persona')
        orch_file = work / 'script_orchestration.json'
        seen_generate['orch_file_exists'] = orch_file.is_file()
        if orch_file.is_file():
            seen_generate['orch_data'] = json.loads(orch_file.read_text(encoding='utf-8'))
        (work / 'video.mp4').write_bytes(b'fake-mp4-data')

    monkeypatch.setattr(pixel_media, 'generate', fake_generate)

    seen_cover_prompts = []

    def handle_cover(request):
        req_json = json.loads(request.content)
        seen_cover_prompts.append(req_json['prompt'])
        raw = BytesIO()
        size = tuple(map(int, req_json['size'].split('x')))
        Image.new('RGB', size, '#1c3a4f').save(raw, format='PNG')
        return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(raw.getvalue()).decode()}]})

    orig_gen = video_covers.generate
    monkeypatch.setattr(
        video_covers,
        'generate',
        lambda *args, **kwargs: orig_gen(*args, **kwargs, transport=httpx.MockTransport(handle_cover)),
    )

    resp = admin.post('/api/assets/pixel', data={
        'draft_id': child_id,
        'version': 1,
        'voice': 'male',
        'scheme': 'lanshu',
        'variant': 'reasoning',
        'cover_ratios': 'portrait',
    })
    assert resp.is_success, resp.text
    job_id = resp.json()['id']
    assert pixel_media.run_once(app)

    # Verify Requirement 5 (script orchestrated BEFORE narration/generate) + fixed boss outro appended (identity only, no consultation CTA)
    # Fixed Boss Manual identity must NOT be overwritten by LLM-suggested persona_role ('9年家庭保障独立顾问')
    assert seen_generate['body'].startswith(polished_text)
    assert seen_generate['body'].endswith('我是张总，9年家庭风险保障独立顾问。')
    assert '欢迎前来咨询' not in seen_generate['body']
    assert '欢迎咨询' not in seen_generate['body']
    assert '错乱句' in seen_generate['raw_body']
    assert seen_generate['orch_file_exists'] is True
    assert seen_generate['orch_data']['applied'] is True

    # Verify Requirement 4 (owner persona resolved & passed into video generation, keeping fixed Boss Manual identity)
    assert seen_generate['owner_persona']['name'] == '张总'
    assert seen_generate['owner_persona']['role'] == '9年家庭风险保障独立顾问'

    # Verify Requirement 1 & 2 (cover follows draft title strictly & matches lanshu:reasoning)
    assert len(seen_cover_prompts) == 1
    assert '通用母稿标题：55岁父母买医疗险先看这3步' in seen_cover_prompts[0]
    assert '封面主标题（必须完整逐字原样排印，严禁改写或替换）：55岁父母配险短视频' in seen_cover_prompts[0]
    assert '别再盲目买医疗险' not in seen_cover_prompts[0]
    assert '推演' in seen_cover_prompts[0]


def test_lanshu_and_pixel_step_clarity_and_persona_rendering(tmp_path):
    # Verify JS syntax of performed_beats.js
    js_path = Path(__file__).resolve().parents[2] / 'scripts/lanshu_upstream/performed_beats.js'
    res = subprocess.run(['node', '--check', str(js_path)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr

    # Verify lanshu_runtime.make_story carries persona cleanly
    persona = {'name': '张总', 'role': '9年家庭保障顾问', 'display': '张总 · 9年家庭保障顾问'}
    story = lanshu_runtime.make_story(
        '爸妈有糖尿病怎么买险',
        [[0.0, 2.5, '第一步先核对体检报告和复查记录。'], [2.5, 5.0, '第二步看清免责和健康告知。']],
        {'beats': [], 'duration': 5.0},
        5.0,
        persona=persona,
    )
    assert story['subtitle'] == '张总 · 9年家庭保障顾问'
    assert story['persona'] == persona
    assert story['recap']['presenter'] == '张总 · 9年家庭保障顾问'

    # Verify lanshu_builtin renders crisp steps + persona without errors
    tokens = lanshu_builtin.kit_tokens('reasoning')
    bg = lanshu_builtin._make_background('reasoning', tokens, 1280, 720)
    fonts = lanshu_builtin._build_fonts(1280)
    beats = [
        {
            'kind': 'opening', 'layout': 'hero', 'start': 0.0, 'end': 2.0,
            'label': '开场', 'headline': '爸妈有糖尿病怎么买险', 'subline': '三步核对不踩坑',
        },
        {
            'kind': 'steps', 'layout': 'steps', 'start': 2.0, 'end': 5.0,
            'label': '核心步骤', 'headline': '投保核对三步走', 'subline': '按顺序核对体检与条款',
            'steps': [
                {'title': '查体检', 'detail': '翻出近两年体检报告与血糖复查记录'},
                {'title': '核健告', 'detail': '逐条对照健康告知问卷如实核对'},
                {'title': '看免责', 'detail': '确认糖尿病及并发症住院责任边界'},
            ],
        },
        {
            'kind': 'close', 'layout': 'summary', 'start': 5.0, 'end': 7.5,
            'label': '要点回顾', 'headline': '核对清单总结', 'points': ['先查体检', '再核健告', '看清免责'],
        },
    ]
    captions = [(0.0, 2.0, '爸妈有糖尿病先别慌。'), (2.0, 5.0, '按三步逐项核对更稳妥。')]
    for t_sample in (0.6, 3.2, 6.2):
        frame = lanshu_builtin._render_frame(
            t_sample, base_bg=bg, style='reasoning', style_name='推演',
            tokens=tokens, title='爸妈有糖尿病只能买防癌险吗', beats=beats,
            captions=captions, duration=7.5, width=1280, height=720,
            large_captions=False, fonts=fonts, persona=persona,
        )
        assert frame.size == (1280, 720)

    # Verify pixel_video renders crisp steps + persona in both 16:9 and 9:16 + variant-matched covers
    root = Path(__file__).resolve().parents[2]
    for aspect, variant in (('16:9', 'arcade'), ('9:16', 'console')):
        px = pixel_video.load_engine(root, aspect_ratio=aspect)
        scenes = pixel_video.game_scenes(
            px, beats, [(0.0, 2.0, '开场'), (2.0, 5.0, '三步走'), (5.0, 7.5, '总结')],
            7.5, '爸妈有糖尿病只能买防癌险吗', variant, 0, '', None, persona=persona,
        )
        assert len(scenes) == 3
        for _, _, low_fn, high_fn in scenes:
            lo = low_fn(3.2)
            hi = lo.resize((px.W, px.H), Image.Resampling.NEAREST)
            high_fn(hi, 3.2)
            assert hi.size == (px.W, px.H)
        cover_dir = tmp_path / f'covers-{variant}'
        cover_dir.mkdir()
        pixel_video.render_covers(
            px, cover_dir, '别再盲目买防癌险', '爸妈有糖尿病先看体检报告',
            palette=1 if variant == 'console' else 0, variant=variant,
            reference_title='爸妈有糖尿病只能买防癌险吗',
        )
        assert (cover_dir / 'cover-portrait.png').is_file()
        assert (cover_dir / 'cover-landscape.png').is_file()


def test_director_prompt_directives_take_deterministic_effect():
    from scripts.video_schemes import render_options, split_emphasis_terms
    from scripts.video_story import build_storyboard, enrich_storyboard

    sample_prompt = '第二段用柱状图对比保费，节奏紧凑，重点突出等待期和免赔额，暖色调，大字幕，不要配乐，封面文案：两款怎么选'
    opts = render_options(sample_prompt)
    assert opts['cover'] == '两款怎么选'
    assert opts['music'] is False
    assert opts['tone'] == 'warm'
    assert opts['large_captions'] is True
    assert opts['pace'] == 'fast'
    assert opts['segment_layouts'] == {2: 'bars'}
    assert opts['emphasis_terms'] == ['等待期', '免赔额']
    assert split_emphasis_terms('等待期和免赔额、保费') == ['等待期', '免赔额', '保费']

    captions = [
        [0.0, 2.2, '康乐一生2026和超级玛丽18号怎么选？'],
        [2.2, 4.6, '先看等待期90天还是180天，差别很大。'],
        [4.6, 7.2, '再看免赔额和住院保费，不同预算选不同方案。'],
        [7.2, 9.8, '最后核对健康告知再投保更安心。'],
    ]
    body = ''.join(c[2] for c in captions)
    story = build_storyboard('两款怎么选', body, captions, 9.8, prompt=sample_prompt)
    assert len(story['beats']) >= 3
    assert story['beats'][1]['layout'] == 'bars'
    assert isinstance(story['beats'][1].get('bars'), list) and len(story['beats'][1]['bars']) >= 2
    assert '等待期' in story['beats'][1]['keywords']
    assert story['applied_directives']['segment_layouts'] == {'2': 'bars'}
    assert story['applied_directives']['pace'] == 'fast'

    # Even if an LLM returned a wrong layout on beat #2, enrich_storyboard MUST enforce the user directive
    raw_llm = {
        'source': 'ai_storyboard',
        'beats': [
            {'start': 0.0, 'end': 3.0, 'layout': 'hero', 'text': captions[0][2], 'headline': '两款对比'},
            {'start': 3.0, 'end': 6.5, 'layout': 'chalk', 'text': captions[1][2] + captions[2][2], 'headline': '条款说明'},
            {'start': 6.5, 'end': 9.8, 'layout': 'summary', 'text': captions[3][2], 'headline': '投保总结'},
        ],
    }
    enforced = enrich_storyboard(raw_llm, '两款怎么选', body, captions, prompt=sample_prompt)
    assert enforced['beats'][1]['layout'] == 'bars'
    assert 'bars' in enforced['beats'][1]
    assert '等待期' in enforced['beats'][1]['keywords']

    # Lanshu make_story must split emphasis joined by "和"
    lanshu_story = lanshu_runtime.make_story(
        '两款怎么选', captions, enforced, 9.8, emphasis=opts['emphasis'],
    )
    assert '等待期' in lanshu_story['lines'][1]['emphasis']
    assert '免赔额' in lanshu_story['lines'][2]['emphasis']


@pytest.mark.skipif(os.environ.get("ITEST_RUN_TEST_VIDEO_SKILL_ENHANCEMENTS_TEST_COVER_PROMPT_US") != "1", reason="非本人历史用例(sonic7077/fc8ab64ccd)，移出默认全量")
def test_cover_prompt_uses_grid_sticker_comparison_blueprint_and_user_prompt():
    portrait_p = video_covers.cover_prompt(
        '竖向 3:4',
        '两款怎么选',
        '康乐一生2026和超级玛丽18号对比，药费不够选哪款？',
        media_type='video',
        ratio_key='portrait',
        reference_title='康乐一生2026对比超级玛丽18号怎么选',
        scheme='pixel',
        variant='arcade',
        user_prompt='暖色调，突出药瓶和盾牌对比，不要配乐',
    )
    assert '方格笔记纸' in portrait_p
    assert '粗白贴纸外描边' in portrait_p
    assert '米黄底黑框圆角标签牌' in portrait_p
    assert '双向箭头' in portrait_p
    assert '底部痛点钩子参考' in portrait_p
    assert '暖色调，突出药瓶和盾牌对比' in portrait_p
    assert '不要配乐' not in portrait_p


def test_chanjing_audio_settings_catalog_and_video_generation(env, monkeypatch):
    import wave as _wave
    from backend.app.integrations.chanjing import ChanjingClient

    app, admin, ip, users = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'lanshu_runtime_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'transition_runtime_ready', lambda: True)

    # Guizang endpoints & health metadata must be completely removed
    assert admin.get('/api/assets/guizang-cards/meta').status_code == 404
    assert 'guizang_runtime' not in admin.get('/api/health').json()

    # Enable ONLY pixel_media + unified framevideo creds (MiniMax disabled, no separate chanjing_audio tab)
    saved = admin.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'minimax_tts': {'enabled': False},
        'framevideo': {
            'enabled': True,
            'app_id': 'cj-shared-app',
            'secret_key': 'cj-shared-secret',
            'voice_id': 'cj-v-1',
            'voice_name': '知性女声',
            'voice_source': 0,
        },
    })
    assert saved.status_code == 200, saved.text
    fv_saved = saved.json()['framevideo']
    assert fv_saved['enabled'] is True
    assert fv_saved['voice_id'] == 'cj-v-1'
    assert fv_saved['voice_name'] == '知性女声'
    assert not fv_saved.get('audio_verified')

    # Before API verification succeeds, Chanjing Audio MUST NOT be unlocked for video generation
    cfg_before = admin.get('/api/assets/pixel/config').json()
    assert cfg_before['chanjing_audio_available'] is False
    draft = short_draft(admin, ip)
    blocked = admin.post('/api/assets/pixel', data={
        'draft_id': draft['id'],
        'version': str(draft['version']),
        'scheme': 'pixel',
        'variant': 'arcade',
        'voice': 'chanjing',
        'cover_ratios': 'none',
    })
    assert blocked.status_code == 409

    # Mock Chanjing HTTP endpoints including standalone /create_audio_task & WAV download
    wav_buf = BytesIO()
    with _wave.open(wav_buf, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b'\x00\x00' * 16000)
    wav_bytes = wav_buf.getvalue()

    def cj_handler(request: httpx.Request):
        path = request.url.path
        if path.endswith('/access_token'):
            return httpx.Response(200, json={'code': 0, 'data': {'access_token': 'tok-cj', 'expire_in': 4102444800}})
        if path.endswith('/list_common_dp'):
            return httpx.Response(200, json={'code': 0, 'data': {'list': [
                {'id': 'dp-1', 'name': '数字人A', 'figures': [{'type': 'sit_body', 'width': 1080, 'height': 1920}]},
            ]}})
        if path.endswith('/list_common_audio'):
            return httpx.Response(200, json={'code': 0, 'data': {'list': [
                {'id': 'cj-v-1', 'name': '知性女声', 'gender': 'female', 'lang': 'zh-CN', 'audio_path': 'https://res.chanjing.cc/v1.mp3'},
                {'id': 'cj-v-2', 'name': '稳重男声', 'gender': 'male', 'lang': 'zh-CN'},
            ]}})
        if path.endswith('/list_customised_audio'):
            return httpx.Response(200, json={'code': 0, 'data': {'list': [
                {'id': 'cj-custom-1', 'name': '老板本人音色', 'status': 2, 'audio_path': 'https://res.chanjing.cc/c1.mp3'},
            ], 'page_info': {'page': 1, 'total_page': 1}}})
        if path.endswith('/create_audio_task'):
            return httpx.Response(200, json={'code': 0, 'data': {'task_id': 'cj-audio-task-99'}})
        if path.endswith('/audio_task_state'):
            return httpx.Response(200, json={'code': 0, 'data': {
                'id': 'cj-audio-task-99',
                'status': 9,
                'full': {'url': 'https://res.chanjing.cc/narration.wav', 'duration': 2.0},
                'subtitles': [{'start_time': 0.0, 'end_time': 2.0, 'subtitle': '禅境音频配音测试正文。'}],
            }})
        if request.url.host == 'res.chanjing.cc':
            return httpx.Response(
                200,
                stream=httpx.ByteStream(wav_bytes),
                headers={'content-type': 'audio/wav', 'content-length': str(len(wav_bytes))},
            )
        return httpx.Response(404)

    orig_init = ChanjingClient.__init__

    def patched_init(self, *args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(cj_handler)
        kwargs['sleep'] = lambda _s: None
        orig_init(self, *args, **kwargs)

    monkeypatch.setattr(ChanjingClient, '__init__', patched_init)

    # Unified framevideo API check verifies token + voices and unlocks Chanjing Audio immediately
    fv_chk = admin.post('/api/settings/framevideo/check')
    assert fv_chk.status_code == 200, fv_chk.text
    assert fv_chk.json() == {'ok': True}
    cfg_after_fv = admin.get('/api/assets/pixel/config').json()
    assert cfg_after_fv['chanjing_audio_available'] is True

    chk = admin.post('/api/settings/chanjing-audio/check')
    assert chk.status_code == 200, chk.text
    assert chk.json()['ok'] is True
    assert chk.json()['audio_verified'] is True
    assert chk.json()['common_count'] == 2
    assert chk.json()['custom_count'] == 1

    cat = admin.get('/api/settings/chanjing-audio/voices')
    assert cat.status_code == 200, cat.text
    assert len(cat.json()['common_voices']) == 2
    assert len(cat.json()['custom_voices']) == 1

    # Pixel config reports enabled=True via unified verified framevideo Chanjing Audio even though MiniMax is disabled!
    cfg = admin.get('/api/assets/pixel/config').json()
    assert cfg['enabled'] is True
    assert cfg['minimax_available'] is False
    assert cfg['chanjing_audio_available'] is True
    assert cfg['chanjing_audio_voice_id'] == 'cj-v-1'
    assert cfg['chanjing_audio_voice_name'] == '知性女声'

    # Enqueue & run a video job using voice='chanjing' and verify synthesize_narration produces wav + captions
    enq = admin.post('/api/assets/pixel', data={
        'draft_id': draft['id'],
        'version': str(draft['version']),
        'scheme': 'pixel',
        'variant': 'arcade',
        'voice': 'chanjing',
        'prompt': '第二段用柱状图，重点突出等待期',
        'cover_ratios': 'none',
    })
    assert enq.status_code == 202, enq.text
    assert enq.json()['voice'] == 'chanjing'
    assert enq.json()['prompt'] == '第二段用柱状图，重点突出等待期'

    seen = {}

    def fake_run_command(cmd, work, *args, **kwargs):
        seen['wav_exists'] = (work / 'narration.wav').is_file()
        seen['captions'] = json.loads((work / 'captions.json').read_text(encoding='utf-8'))
        (work / 'video.mp4').write_bytes(b'chanjing-audio-mp4')

    monkeypatch.setattr(pixel_media, 'run_command', fake_run_command)
    assert pixel_media.run_once(app)
    assert seen['wav_exists'] is True
    assert len(seen['captions']) == 1
    assert '禅境音频配音测试正文' in seen['captions'][0][2]

    # Changing framevideo app_id must revoke audio_verified until re-tested
    admin.put('/api/settings', json={
        'framevideo': {'enabled': True, 'app_id': 'cj-new-unverified-app'},
    })
    cfg_after_change = admin.get('/api/assets/pixel/config').json()
    assert cfg_after_change['chanjing_audio_available'] is False


def test_owner_outro_and_unified_step_paragraph_storyboard():
    from scripts import video_story
    persona = {'name': '张总', 'role': '9年家庭风险保障独立顾问', 'display': '张总 · 9年家庭风险保障独立顾问'}
    outro = video_director.build_owner_outro_line(persona)
    assert outro == '我是张总，9年家庭风险保障独立顾问。'
    assert '欢迎前来咨询' not in outro
    assert video_director.build_owner_outro_line({'name': '张总'}) == '我是张总。'

    body = (
        '爸妈有糖尿病，就只能买防癌险吗？\n\n'
        '接下来，你要看懂保险公司给出的五种结论。\n\n'
        '标准体，按正常条件买。\n\n'
        '除外，能买但写明除外的费用不赔。\n\n'
        '加费，得多交保费。\n\n'
        '延期，要问清楚还缺什么检查。\n\n'
        '拒保，说明这次申请没通过。\n\n'
        '今天你就做三件事。把爸妈的病历按日期放好。对照投保问题如实回答。请保险公司指出合同保障条款。'
    )
    with_outro = video_director.append_owner_outro(body, persona)
    assert with_outro.endswith(outro)
    # Idempotent: calling twice does not duplicate outro
    assert video_director.append_owner_outro(with_outro, persona) == with_outro

    import re
    sents = [s.strip() for s in re.split(r'(?<=[。！？])|\n+', with_outro) if s.strip()]
    t = 0.0
    caps = []
    for s in sents:
        dur = max(1.6, len(s) * 0.18)
        caps.append([round(t, 2), round(t + dur, 2), s])
        t += dur
    sb = video_story.build_storyboard('爸妈有糖尿病只能买防癌险吗', with_outro, caps, round(t, 2))
    step_beats = [b for b in sb['beats'] if b['layout'] == 'steps']
    assert len(step_beats) >= 2
    # The "三件事" paragraph must display all 3 steps together in one unified steps beat (not just step 1)
    three_beat = next((b for b in step_beats if '三件事' in b.get('text', '') or '病历' in b.get('text', '')), None)
    assert three_beat is not None
    assert len(three_beat['steps']) == 3
    assert [s['num'] for s in three_beat['steps']] == [1, 2, 3]
    # All beats in the 5-conclusion group stay unified in `steps` with matching scene_bg
    five_beats = [b for b in sb['beats'] if any(k in b.get('text', '') for k in ('标准体', '除外', '加费', '延期', '拒保'))]
    assert len(five_beats) >= 1
    assert all(b['layout'] == 'steps' for b in five_beats)
    assert len({b['scene_bg'] for b in five_beats}) == 1
    assert sb['beats'][-1]['layout'] == 'summary'
    assert '我是张总' in sb['beats'][-1]['text']
    assert '欢迎前来咨询' not in sb['beats'][-1]['text']


def test_console_no_scanline_mask_and_gold_namecard_outro_render(tmp_path):
    persona = {'name': '张总', 'role': '9年家庭风险保障独立顾问', 'display': '张总 · 9年家庭风险保障独立顾问'}
    outro = video_director.build_owner_outro_line(persona)
    beats = [
        {
            'start': 0.0, 'end': 3.5, 'layout': 'steps', 'kind': 'steps', 'scene_bg': 'study',
            'headline': '今天你就做三件事', 'subline': '三步核对清楚', 'text': '把病历放好 对照回答 核对条款',
            'steps': [
                {'num': 1, 'title': '第1步', 'detail': '把爸妈的病历和复查记录按日期放好', 'at': 0.2},
                {'num': 2, 'title': '第2步', 'detail': '对照投保页面的问题如实回答', 'at': 1.0},
                {'num': 3, 'title': '第3步', 'detail': '请保险公司指出合同里哪一段写了保障条件', 'at': 1.8},
            ],
        },
        {
            'start': 3.5, 'end': 6.5, 'layout': 'summary', 'kind': 'close', 'scene_bg': 'hall',
            'headline': '专业咨询', 'subline': outro, 'text': outro, 'takeaways': [outro],
        },
    ]
    caps = [[0.0, 3.5, '今天你就做三件事'], [3.5, 6.5, outro]]
    for ar in ('16:9', '9:16'):
        px = pixel_video.load_engine(Path(__file__).resolve().parents[2], aspect_ratio=ar)
        scenes = pixel_video.game_scenes(
            px, beats, caps, 6.5, '爸妈有糖尿病只能买防癌险吗', 'console', 1, '', None,
            persona=persona, outro_line=outro,
        )
        # Render step frame at t=2.5 (all 3 steps visible) and outro frame at t=5.0
        for idx, check_t in ((0, 2.5), (1, 5.0)):
            lo = scenes[idx][2](check_t)
            hi = lo.resize((px.W, px.H), Image.Resampling.NEAREST)
            scenes[idx][3](hi, check_t)
            # Top-left gold namecard border pixel must contain warm gold (high R, high G, lower B)
            box_crop = hi.crop((20, 64, 180, 152)).convert('RGB')
            gold_pixels = sum(1 for r, g, b in box_crop.getdata() if r >= 220 and g >= 175 and b <= 145)
            assert gold_pixels >= 120, f'Expected luminous gold namecard border at top-left ({ar}), got {gold_pixels}'


def test_cover_interrupted_on_restart_auto_resumes_instead_of_failing(env, monkeypatch):
    app, admin, ip, _ = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'lanshu_runtime_ready', lambda: True)
    draft = short_draft(admin, ip)
    admin.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'image_generation': {'enabled': True, 'base_url': 'https://img.example.com/v1', 'api_key': 'img-key', 'model': 'img-m'},
    })
    # Seed a job that finished rendering video.mp4 and was interrupted in covering stage on restart
    job_id = 'job-cover-interrupted-1'
    work = pixel_media.job_root(app, job_id)
    work.mkdir(parents=True, exist_ok=True)
    (work / 'video.mp4').write_bytes(b'completed-video-bytes')
    owner_id = admin.get('/api/auth/me').json()['id']
    with app.state.Session.begin() as db:
        from backend.app.db import Record, now as db_now
        db.add(Record(
            id=job_id,
            kind='pixel_media_jobs',
            owner_id=owner_id,
            payload={
                'draft_id': draft['id'],
                'version': draft['version'],
                'voice': 'chanjing',
                'requested_by': owner_id,
                'status': 'covering',
                'progress': 99,
                'scheme': 'pixel',
                'variant': 'console',
                'aspect_ratio': '16:9',
                'quality': 'refined',
                'prompt': '',
                'cover_ratios': ['portrait'],
                'worker_lock': True,
                'lease_until': db_now(),
                'external_covers': True,
                'cover_only': False,
            },
        ))

    def fake_covers(work_dir, image_settings, secrets, title, body, requested_covers, **kwargs):
        (work_dir / 'cover-portrait.png').write_bytes(b'png-bytes')

    monkeypatch.setattr(video_covers, 'generate', fake_covers)
    assert pixel_media.run_once(app) is True
    with app.state.Session() as db:
        from backend.app.db import Record
        rec = db.get(Record, job_id)
        assert rec.payload['status'] == 'ready'
        assert rec.payload.get('cover_error') is None
        assert (work / 'cover-portrait.png').is_file()



def test_lanshu_hf_check_accepts_clean_lint_runtime_and_rejects_real_errors(tmp_path, monkeypatch):
    class FakeProc:
        def __init__(self, out, rc=0):
            self._out = out
            self.returncode = rc
            self.pid = 999999

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            return self._out, ''

    advisory_json = json.dumps({
        'ok': False,
        'lint': {'ok': True, 'errorCount': 0, 'findings': []},
        'runtime': {'ok': True, 'errorCount': 0, 'findings': []},
        'contrast': {'ok': False, 'errorCount': 1},
    })
    monkeypatch.setattr(lanshu_runtime.subprocess, 'Popen', lambda *a, **kw: FakeProc(advisory_json, rc=1))
    assert lanshu_runtime._run_hf_check(['node'], tmp_path, {}, allow_advisory_visual=True) is True
    assert lanshu_runtime._run_hf_check(['node'], tmp_path, {}, allow_advisory_visual=False) is False

    bad_lint_json = json.dumps({
        'ok': False,
        'lint': {'ok': False, 'errorCount': 1},
        'runtime': {'ok': True, 'errorCount': 0},
    })
    monkeypatch.setattr(lanshu_runtime.subprocess, 'Popen', lambda *a, **kw: FakeProc(bad_lint_json, rc=1))
    assert lanshu_runtime._run_hf_check(['node'], tmp_path, {}, allow_advisory_visual=True) is False


def test_parallel_writer_jobs_execute_concurrently(env, monkeypatch):
    import threading
    import time
    from backend.app import worker
    from backend.app.db import Record

    app, admin, ip, _ = env
    admin.put('/api/settings', json={
        'model': {'enabled': True, 'base_url': 'https://llm.example/v1', 'model': 'llm-v1', 'api_key': 'llm-key'},
    })
    owner_id = admin.get('/api/auth/me').json()['id']

    job_ids = []
    with app.state.Session.begin() as db:
        for idx in range(3):
            rec = Record(
                kind='jobs',
                ip_id=ip['id'],
                owner_id=owner_id,
                payload={
                    'status': 'queued',
                    'progress': 5,
                    'stage': '排队等待执行',
                    'context': {
                        'topic': f'并发测试稿件{idx + 1}',
                        'skill': 'short-video',
                        'prompt': f'写一篇关于测试主题{idx + 1}的短视频口播稿',
                        'sources': [],
                        'rule_ids': [],
                    },
                },
            )
            db.add(rec)
            db.flush()
            job_ids.append(rec.id)

    lock = threading.Lock()
    active = {'now': 0, 'peak': 0}

    def fake_post_chat(*args, **kwargs):
        with lock:
            active['now'] += 1
            active['peak'] = max(active['peak'], active['now'])
        time.sleep(0.25)
        with lock:
            active['now'] -= 1
        return httpx.Response(
            200,
            request=httpx.Request('POST', 'https://llm.example/v1/chat/completions'),
            json={'choices': [{'message': {'content': '这是一篇用于验证多写手并发异步生成的测试口播正文内容，确保逻辑顺畅完整。'}}]},
        )

    import backend.app.credits as credits_mod
    monkeypatch.setattr(credits_mod, 'post_chat_completions', fake_post_chat)

    threads = [threading.Thread(target=worker.run_next_writer_job, args=(app,)) for _ in range(3)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=10)

    assert active['peak'] >= 2, f'Expected concurrent execution (peak >= 2), got peak={active["peak"]}'
    with app.state.Session.begin() as db:
        for jid in job_ids:
            j = db.get(Record, jid)
            assert j.payload['status'] == 'completed', j.payload


def test_chanjing_audition_endpoint_returns_preview_url(env, monkeypatch):
    from backend.app.integrations.chanjing import ChanjingClient

    app, admin, _, _ = env

    def cj_handler(request: httpx.Request):
        path = request.url.path
        if path.endswith('/access_token'):
            return httpx.Response(200, json={'code': 0, 'data': {'access_token': 'tok-aud', 'expire_in': 4102444800}})
        if path.endswith('/list_common_audio'):
            return httpx.Response(200, json={'code': 0, 'data': {'list': [
                {'id': 'cj-m1', 'name': '沉稳男声', 'gender': 'male', 'lang': 'zh-CN', 'audition': 'https://res.chanjing.cc/male.wav'},
                {'id': 'cj-f1', 'name': '知性女声', 'gender': 'female', 'lang': 'zh-CN', 'audition': 'https://res.chanjing.cc/female.wav'},
            ]}})
        if path.endswith('/list_customised_audio'):
            return httpx.Response(200, json={'code': 0, 'data': {'list': [], 'page_info': {'page': 1, 'total_page': 1}}})
        return httpx.Response(404)

    orig_init = ChanjingClient.__init__
    monkeypatch.setattr(
        ChanjingClient,
        '__init__',
        lambda self, *a, **kw: orig_init(self, *a, **{**kw, 'transport': httpx.MockTransport(cj_handler), 'sleep': lambda _s: None}),
    )
    assert admin.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'framevideo': {'enabled': True, 'app_id': 'aud-app', 'secret_key': 'aud-sec'},
    }).is_success
    assert admin.post('/api/settings/chanjing-audio/check').is_success

    res_m = admin.post('/api/assets/pixel/chanjing-audition', json={'voice': 'chanjing_male'})
    assert res_m.status_code == 200, res_m.text
    assert res_m.json()['preview_url'] == 'https://res.chanjing.cc/male.wav'

    res_f = admin.post('/api/assets/pixel/chanjing-audition', json={'voice': 'chanjing_female'})
    assert res_f.status_code == 200, res_f.text
    assert res_f.json()['preview_url'] == 'https://res.chanjing.cc/female.wav'


def test_prepare_storyboard_preserves_actual_wav_duration_for_ai_storyboard(tmp_path):
    """ai_storyboard with trailing TTS silence must preserve actual WAV duration so verify_render matches."""
    import struct
    import wave
    from scripts.video_story import prepare_storyboard

    sr = 22050
    wav_dur = 6.0
    with wave.open(str(tmp_path / 'narration.wav'), 'wb') as wf:
        wf.setparams((1, 2, sr, 0, 'NONE', 'not compressed'))
        wf.writeframes(struct.pack('<' + 'h' * int(sr * wav_dur), *([0] * int(sr * wav_dur))))
    # Captions end 0.8s earlier than WAV (trailing silence from TTS)
    captions = [[0.0, 2.4, '年金大单能从短视频开始吗？'], [2.5, 5.2, '先帮客户理清需求再聊产品。']]
    (tmp_path / 'captions.json').write_text(json.dumps(captions, ensure_ascii=False), encoding='utf-8')
    (tmp_path / 'storyboard.json').write_text(json.dumps({
        'source': 'ai_storyboard',
        'title': '年金大单',
        'beats': [
            {'start': 0.0, 'end': 2.4, 'text': '年金大单能从短视频开始吗？', 'kind': 'opening', 'layout': 'hero', 'headline': '短视频做大单'},
            {'start': 2.4, 'end': 5.2, 'text': '先帮客户理清需求再聊产品。', 'kind': 'steps', 'layout': 'steps', 'headline': '先聊需求'},
        ],
    }, ensure_ascii=False), encoding='utf-8')

    sb = prepare_storyboard(tmp_path, {'title': '年金大单', 'body': '年金大单能从短视频开始吗？先帮客户理清需求再聊产品。'})
    assert abs(sb['duration'] - 6.0) < 0.01
    assert abs(sb['beats'][-1]['end'] - 6.0) < 0.01


def test_prepare_storyboard_repairs_overlapping_chanjing_captions(tmp_path):
    """Overlapping or tail-overshooting cloud TTS captions on disk are repaired before make_story."""
    import struct
    import wave
    from scripts.lanshu_runtime import make_story
    from scripts.video_story import prepare_storyboard

    sr = 22050
    wav_dur = 5.5
    with wave.open(str(tmp_path / 'narration.wav'), 'wb') as wf:
        wf.setparams((1, 2, sr, 0, 'NONE', 'not compressed'))
        wf.writeframes(struct.pack('<' + 'h' * int(sr * wav_dur), *([0] * int(sr * wav_dur))))
    # Slightly overlapping & tail slightly exceeding WAV duration (real Chanjing edge case)
    bad_captions = [
        [0.0, 2.6, '第一步先看家庭保障缺口。'],
        [2.52, 5.75, '第二步再核对条款与免责。'],
    ]
    (tmp_path / 'captions.json').write_text(json.dumps(bad_captions, ensure_ascii=False), encoding='utf-8')
    sb = prepare_storyboard(tmp_path, {'title': '保障核对', 'body': '第一步先看家庭保障缺口。第二步再核对条款与免责。'})
    fixed = json.loads((tmp_path / 'captions.json').read_text(encoding='utf-8'))
    assert fixed[0][1] <= fixed[1][0]
    assert fixed[-1][1] <= wav_dur + 1e-4
    story = make_story('保障核对', fixed, sb, wav_dur)
    assert len(story['lines']) == 2


def test_chanjing_caption_rows_deduplicates_overlaps():
    from backend.app.integrations.chanjing import caption_rows

    rows = caption_rows([
        {'start_time': 0.0, 'end_time': 2.1, 'subtitle': '第一句'},
        {'start_time': 2.0, 'end_time': 4.5, 'subtitle': '第二句'},
        {'start_time': 4.4, 'end_time': 6.9, 'subtitle': '第三句'},
    ], 6.0)
    assert len(rows) == 3
    for idx in range(len(rows) - 1):
        assert rows[idx][1] <= rows[idx + 1][0]
    assert rows[-1][1] <= 6.0


def test_lanshu_video_falls_back_to_builtin_when_hf_verify_fails(tmp_path, monkeypatch):
    """If HyperFrames output fails verify_render, lanshu_video must clean stale video.mp4 and fall back cleanly."""
    import struct
    import wave
    import sys as _sys
    from scripts import lanshu_video

    sr = 22050
    wav_dur = 3.0
    with wave.open(str(tmp_path / 'narration.wav'), 'wb') as wf:
        wf.setparams((1, 2, sr, 0, 'NONE', 'not compressed'))
        wf.writeframes(struct.pack('<' + 'h' * int(sr * wav_dur), *([0] * int(sr * wav_dur))))
    (tmp_path / 'captions.json').write_text(json.dumps([[0.0, 3.0, '测试降级兜底逻辑。']], ensure_ascii=False), encoding='utf-8')
    manifest = tmp_path / 'job.json'
    manifest.write_text(json.dumps({
        'title': '测试兜底',
        'body': '测试降级兜底逻辑。',
        'scheme': 'lanshu',
        'variant': 'notebook',
        'external_covers': True,
    }, ensure_ascii=False), encoding='utf-8')

    calls = {'builtin': 0, 'verify': 0}

    def fake_render_lanshu(_m):
        (tmp_path / 'video.mp4').write_bytes(b'corrupt-hf-output')

    def fake_mix(_w):
        pass

    def fake_builtin(work, spec, sb):
        calls['builtin'] += 1
        assert not (work / 'video.mp4').exists(), 'stale HF video.mp4 should be removed before builtin fallback'
        (work / 'video.mp4').write_bytes(b'clean-builtin-output')

    def fake_verify(work, scheme, expected, *, covers=True):
        calls['verify'] += 1
        if (work / 'video.mp4').read_bytes() == b'corrupt-hf-output':
            raise ValueError('static frames')
        assert abs(expected - (wav_dur + lanshu_video.OUTRO_TAIL_SECONDS)) < 0.01
        return {'width': 1920, 'height': 1080, 'fps': 30, 'duration': expected}

    monkeypatch.setattr(lanshu_video, 'runtime_ready', lambda: True)
    monkeypatch.setattr(lanshu_video, 'render_lanshu', fake_render_lanshu)
    monkeypatch.setattr(lanshu_video, 'mix_narration', fake_mix)
    monkeypatch.setattr(lanshu_video, 'render_builtin_lanshu', fake_builtin)
    monkeypatch.setattr(lanshu_video, 'verify_render', fake_verify)
    monkeypatch.setattr(_sys, 'argv', ['lanshu_video.py', '--manifest', str(manifest)])

    lanshu_video.main()
    assert calls['builtin'] == 1
    assert calls['verify'] == 2
    assert (tmp_path / 'video.mp4').read_bytes() == b'clean-builtin-output'


def test_lanshu_3d_templates_removed_and_rejected(env, monkeypatch):
    from scripts import lanshu_runtime, video_schemes

    _, admin, ip, _ = env
    monkeypatch.setattr(pixel_media, 'lanshu_runtime_ready', lambda: True)
    assert admin.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'minimax_tts': {'enabled': True, 'api_key': 'sk-test-key'},
    }).is_success

    assert 'cinematic' not in video_schemes.LANSHU_STYLES
    assert 'clay' not in video_schemes.LANSHU_STYLES
    assert len(video_schemes.LANSHU_STYLES) == 10
    assert set(lanshu_runtime.UPSTREAM_STYLES) == set(video_schemes.LANSHU_STYLES)
    assert not (lanshu_runtime.SOURCES / 'kits' / 'v6-cinematic').exists()
    assert not (lanshu_runtime.SOURCES / 'kits' / 'v9-clay').exists()

    cfg = admin.get('/api/assets/pixel/config').json()
    lanshu_variants = [v['id'] for s in cfg['schemes'] if s['id'] == 'lanshu' for v in s['variants']]
    assert len(lanshu_variants) == 10
    assert 'cinematic' not in lanshu_variants and 'clay' not in lanshu_variants

    draft = admin.post('/api/drafts', json={
        'ip_id': ip['id'], 'title': '短稿测试', 'body': '这是一段用于校验模板下线的短视频文案。',
        'skill_id': 'original-video-writer',
    }).json()
    assert admin.post(f"/api/drafts/{draft['id']}/approve", json={'version': draft['version']}).is_success
    for retired in ('cinematic', 'clay'):
        resp = admin.post('/api/assets/pixel', data={
            'draft_id': draft['id'], 'version': draft['version'],
            'scheme': 'lanshu', 'variant': retired, 'voice': 'male',
        })
        assert resp.status_code == 422


def test_cleanup_hyperframes_history_cache_reclaims_target_orphan_and_stale(tmp_path):
    import os
    import time
    from scripts.lanshu_runtime import cleanup_hyperframes_history_cache

    hist = tmp_path / 'history'
    hist.mkdir()

    # 1. Snapshot matching just-finished project_dir -> must be removed immediately
    finished_proj = tmp_path / 'finished-project'
    finished_proj.mkdir()
    snap_current = hist / 'snap-current'
    snap_current.mkdir()
    (snap_current / 'project.json').write_text(json.dumps({'dir': str(finished_proj)}), encoding='utf-8')
    (snap_current / 'blob.bin').write_bytes(b'x' * 4096)

    # 2. Orphan snapshot whose project dir no longer exists -> must be removed immediately
    snap_orphan = hist / 'snap-orphan'
    snap_orphan.mkdir()
    (snap_orphan / 'project.json').write_text(json.dumps({'dir': str(tmp_path / 'deleted-project')}), encoding='utf-8')
    (snap_orphan / 'blob.bin').write_bytes(b'y' * 2048)

    # 3. Stale snapshot older than max_age_seconds -> must be removed
    other_live = tmp_path / 'other-live-old'
    other_live.mkdir()
    snap_stale = hist / 'snap-stale'
    snap_stale.mkdir()
    (snap_stale / 'project.json').write_text(json.dumps({'dir': str(other_live)}), encoding='utf-8')
    (snap_stale / 'blob.bin').write_bytes(b'z' * 1024)
    old_ts = time.time() - 7200
    os.utime(snap_stale, (old_ts, old_ts))

    # 4. Active fresh snapshot belonging to another existing project -> must be preserved
    active_proj = tmp_path / 'active-other-project'
    active_proj.mkdir()
    snap_active = hist / 'snap-active'
    snap_active.mkdir()
    (snap_active / 'project.json').write_text(json.dumps({'dir': str(active_proj)}), encoding='utf-8')
    (snap_active / 'blob.bin').write_bytes(b'w' * 512)

    res = cleanup_hyperframes_history_cache(finished_proj, max_age_seconds=1800, roots=[hist])
    assert res['removed'] == 3
    assert res['freed_bytes'] >= 4096 + 2048 + 1024
    assert not snap_current.exists()
    assert not snap_orphan.exists()
    assert not snap_stale.exists()
    assert snap_active.exists()


def test_cloud_framevideo_and_local_render_run_concurrently_decoupled(env, monkeypatch):
    """Cloud digital-human waiting (framevideo) must run concurrently with local pixel/lanshu rendering,
    while local rendering stays serialized at 1 concurrent slot."""
    import threading

    app, admin, ip, _ = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'framevideo_runtime_ready', lambda: True)
    assert admin.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'minimax_tts': {'enabled': True, 'api_key': 'sk-test-key'},
        'framevideo': {'enabled': True, 'app_id': 'cj-app', 'secret_key': 'cj-sec'},
    }).is_success

    def mk_draft(title: str):
        d = admin.post('/api/drafts', json={
            'ip_id': ip['id'], 'title': title, 'body': f'{title}的口播测试文案。',
            'skill_id': 'original-video-writer',
        }).json()
        assert admin.post(f"/api/drafts/{d['id']}/approve", json={'version': d['version']}).is_success
        return d

    d_local_1 = mk_draft('本地渲染一')
    d_cloud_1 = mk_draft('云端数字人一')
    d_cloud_2 = mk_draft('云端数字人二')
    d_local_2 = mk_draft('本地渲染二')

    j_local_1 = admin.post('/api/assets/pixel', data={
        'draft_id': d_local_1['id'], 'version': d_local_1['version'], 'scheme': 'pixel', 'voice': 'male',
    }).json()
    j_cloud_1 = admin.post('/api/assets/pixel', data={
        'draft_id': d_cloud_1['id'], 'version': d_cloud_1['version'], 'scheme': 'framevideo', 'voice': 'female',
    }).json()
    j_cloud_2 = admin.post('/api/assets/pixel', data={
        'draft_id': d_cloud_2['id'], 'version': d_cloud_2['version'], 'scheme': 'framevideo', 'voice': 'female',
    }).json()
    j_local_2 = admin.post('/api/assets/pixel', data={
        'draft_id': d_local_2['id'], 'version': d_local_2['version'], 'scheme': 'pixel', 'voice': 'male',
    }).json()

    barrier = threading.Barrier(3, timeout=10)
    state_lock = threading.Lock()
    stats = {'active': 0, 'peak': 0, 'local_active': 0, 'local_peak': 0, 'second_local_blocked': None}

    def fake_local(work, payload, stage, **_kw):
        with state_lock:
            stats['active'] += 1
            stats['peak'] = max(stats['peak'], stats['active'])
            stats['local_active'] += 1
            stats['local_peak'] = max(stats['local_peak'], stats['local_active'])
        try:
            if payload['title'] == '本地渲染一':
                # Verify a second local worker cannot preempt local slot while local-1 holds it
                stats['second_local_blocked'] = (pixel_media.run_once(app, lane='local', slot='local') is False)
                barrier.wait()
            for filename, _ in pixel_media.OUTPUTS.values():
                (work / filename).write_bytes(b'local-video')
        finally:
            with state_lock:
                stats['active'] -= 1
                stats['local_active'] -= 1

    def fake_cloud(work, payload, stage, checkpoint, *, credentials, **_kw):
        with state_lock:
            stats['active'] += 1
            stats['peak'] = max(stats['peak'], stats['active'])
        try:
            barrier.wait()
            for filename, _ in pixel_media.OUTPUTS.values():
                (work / filename).write_bytes(b'cloud-video')
        finally:
            with state_lock:
                stats['active'] -= 1

    monkeypatch.setattr(pixel_media, 'generate', fake_local)
    monkeypatch.setattr(pixel_media, 'generate_framevideo', fake_cloud)

    t_local = threading.Thread(target=pixel_media.run_once, kwargs={'app': app, 'lane': 'local', 'slot': 'local'})
    t_c1 = threading.Thread(target=pixel_media.run_once, kwargs={'app': app, 'lane': 'cloud', 'slot': 'cloud-1'})
    t_c2 = threading.Thread(target=pixel_media.run_once, kwargs={'app': app, 'lane': 'cloud', 'slot': 'cloud-2'})
    for th in (t_local, t_c1, t_c2):
        th.start()
    for th in (t_local, t_c1, t_c2):
        th.join(timeout=12)

    # All 3 (1 local + 2 cloud) ran simultaneously while local slot stayed strictly 1
    assert stats['peak'] == 3, stats
    assert stats['local_peak'] == 1, stats
    assert stats['second_local_blocked'] is True

    # Remaining second local job completes cleanly once local slot is freed
    assert pixel_media.run_once(app, lane='local', slot='local') is True
    for d in (d_local_1, d_cloud_1, d_cloud_2, d_local_2):
        st = admin.get('/api/assets/pixel', params={'draft_id': d['id'], 'version': d['version']}).json()
        assert st['job']['status'] == 'ready', st
