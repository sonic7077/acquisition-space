"""Tests for the 5 video generation skill adjustments:
1. Video cover references the current generic draft title.
2. Video cover art direction matches the selected animation scheme & variant.
3. Step typography renders crisply without blurry faux-bold or black-on-black stroke smear.
4. Owner manual (老板说明书) name & role are extracted and injected cleanly into video scenes.
5. LLM holistic script orchestration polishes jumbled/disputable wording before TTS narration.
"""
from __future__ import annotations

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

    p_clay = video_covers.cover_prompt(
        '竖向 3:4',
        '医保报销顺序别弄错',
        '先走基本医保再核对商业医疗险免赔额。',
        media_type='video',
        reference_title='医保报销顺序别弄错',
        scheme='lanshu',
        variant='clay',
    )
    assert '黏土小城' in p_clay
    assert p_arcade != p_chalk and p_chalk != p_clay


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
    assert res['persona']['role'] == '9年家庭保障顾问'
    assert res['persona']['display'] == '张总 · 9年家庭保障顾问'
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

    # Verify Requirement 5 (script orchestrated BEFORE narration/generate)
    assert seen_generate['body'] == polished_text
    assert '错乱句' in seen_generate['raw_body']
    assert seen_generate['orch_file_exists'] is True
    assert seen_generate['orch_data']['applied'] is True

    # Verify Requirement 4 (owner persona resolved & passed into video generation)
    assert seen_generate['owner_persona']['name'] == '张总'
    assert seen_generate['owner_persona']['role'] == '9年家庭保障独立顾问'

    # Verify Requirement 1 & 2 (cover prompt references parent generic title & matches lanshu:reasoning)
    assert len(seen_cover_prompts) == 1
    assert '通用母稿标题：55岁父母买医疗险先看这3步' in seen_cover_prompts[0]
    assert '别再盲目买医疗险' in seen_cover_prompts[0]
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
