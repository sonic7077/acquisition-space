"""Comprehensive tests for the Pixel + Lanshu official-grade overhaul (Modes A + B + C)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import wave

import pytest

from backend.app import pixel_media, video_director
from backend.tests.test_pixel_media import UNIFIED_AUDIO_SETTINGS, short_draft
from backend.tests.test_writer_profiles import env
from scripts import lanshu_builtin, lanshu_runtime, pixel_video
from scripts.video_story import build_storyboard, enrich_storyboard

ROOT = Path(__file__).resolve().parents[2]


def test_transcribe_script_is_bundled_and_discoverable():
    script = pixel_video.find_transcribe_script(ROOT)
    assert script is not None and script.is_file()
    assert script.name == 'transcribe.py'


def test_validate_custom_beats_js_security_and_contract():
    valid = (
        '(function(){ window.Beats = function(api) {'
        ' const items = api.story.lines.map(l => ({ render(t) { return t - l.start; } }));'
        ' return { render(t) { for (const x of items) x.render(t); } }; }; })();'
    )
    ok, reason = video_director.validate_custom_beats_js(valid)
    assert ok is True, reason

    for bad in (
        'window.Beats = function(api){ fetch("https://evil.test"); return { render(t){} }; };',
        'window.Beats = function(api){ eval("1+1"); return { render(t){} }; };',
        'window.Beats = function(api){ const x = document.cookie; return { render(t){} }; };',
        'window.Beats = function(api){ return {}; };',
        'console.log("no beats");',
    ):
        ok, _ = video_director.validate_custom_beats_js(bad)
        assert ok is False


def test_direct_storyboard_parses_rich_llm_json_and_falls_back_cleanly(env, monkeypatch):
    app, client, _, _ = env
    captions = [
        [0.0, 2.0, '买重疾险别只看保费，先看赔付比例。'],
        [2.0, 4.5, '对比两款方案，A 款仅赔 50%，B 款赔 100%。'],
        [4.5, 7.0, '保额减去免赔额等于实际到手理赔金。'],
    ]
    # Without LLM enabled -> falls back to enriched rule storyboard
    fallback = video_director.direct_storyboard(
        app, title='重疾险避坑', body=''.join(c[2] for c in captions),
        captions=captions, scheme='lanshu', variant='editorial', aspect_ratio='16:9',
    )
    assert fallback['source'] == 'rule_storyboard'
    assert len(fallback['beats']) >= 2
    assert all('layout' in b and 'headline' in b and 'keywords' in b for b in fallback['beats'])

    # Enable model config and stub LLM response
    assert client.put('/api/settings', json={
        'model': {'enabled': True, 'base_url': 'https://llm.example/v1', 'model': 'gpt-test', 'api_key': 'sk-test'},
    }).is_success
    assert video_director.llm_director_ready(app) is True

    fake_llm = json.dumps({
        'chapters': [{'title': '先看比例', 'start': 0.0}, {'title': '赔付公式', 'start': 4.5}],
        'recap_points': [{'title': '比例优先', 'text': '不要只看表面保费'}],
        'beats': [
            {
                'start': 0.0, 'end': 2.0, 'layout': 'warning', 'headline': '别只看保费',
                'subline': '优先核对赔付比例', 'keywords': ['保费', '赔付比例'], 'stamp': '避坑',
                'callout': '低保费背后常藏低比例限制', 'scene_bg': 'chasm', 'text': captions[0][2],
            },
            {
                'start': 2.0, 'end': 4.5, 'layout': 'bars', 'headline': '两款方案赔付对比',
                'subline': '差距高达一倍', 'keywords': ['50%', '100%'], 'stamp': '数据对比',
                'bars': [
                    {'label': 'A 款方案', 'value': 50, 'max': 100, 'value_text': '50%', 'tone': 'warn'},
                    {'label': 'B 款方案', 'value': 100, 'max': 100, 'value_text': '100%', 'tone': 'accent'},
                ],
                'scene_bg': 'classroom', 'text': captions[1][2],
            },
            {
                'start': 4.5, 'end': 7.0, 'layout': 'formula', 'headline': '理赔计算公式',
                'subline': '算清实际到手金额', 'keywords': ['保额', '免赔额'], 'stamp': '公式',
                'formula': {'parts': [
                    {'text': '保额', 'role': 'term', 'sub': '上限'},
                    {'text': '-', 'role': 'op', 'sub': ''},
                    {'text': '免赔额', 'role': 'term', 'sub': '门槛'},
                    {'text': '=', 'role': 'op', 'sub': ''},
                    {'text': '实际理赔', 'role': 'res', 'sub': '到手'},
                ]},
                'scene_bg': 'chalk', 'text': captions[2][2],
            },
        ],
    }, ensure_ascii=False)
    monkeypatch.setattr(video_director, '_call_director_llm', lambda *_a, **_kw: fake_llm)
    directed = video_director.direct_storyboard(
        app, title='重疾险避坑', body=''.join(c[2] for c in captions),
        captions=captions, scheme='lanshu', variant='editorial', aspect_ratio='16:9',
        prompt='第二段用柱状图对比，结尾用公式拆解', quality='refined',
    )
    assert directed['source'] == 'ai_refined_storyboard'
    assert [b['layout'] for b in directed['beats']] == ['warning', 'bars', 'formula']
    assert directed['beats'][1]['bars'][1]['value_text'] == '100%'
    assert len(directed['beats'][2]['formula']['parts']) == 5


def test_api_accepts_aspect_ratio_quality_freeform_prompt_and_exposes_diagnostics(env, monkeypatch):
    app, client, ip, _ = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'lanshu_engine_mode', lambda: 'hyperframes')
    monkeypatch.setattr(pixel_media, 'pixel_word_align_ready', lambda: True)
    assert client.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'minimax_tts': UNIFIED_AUDIO_SETTINGS,
        'model': {'enabled': True, 'base_url': 'https://llm.example/v1', 'model': 'gpt-test', 'api_key': 'sk-test'},
    }).is_success

    cfg = client.get('/api/assets/pixel/config').json()
    assert cfg['lanshu_engine'] == 'hyperframes'
    assert cfg['llm_director_ready'] is True
    assert cfg['pixel_word_align_ready'] is True
    assert cfg['diagnostics']['lanshu_hyperframes_ready'] is True
    pixel_scheme = next(s for s in cfg['schemes'] if s['id'] == 'pixel')
    assert pixel_scheme['supported_aspects'] == ['16:9']
    assert pixel_scheme['default_aspect'] == '16:9'
    markmap_scheme = next(s for s in cfg['schemes'] if s['id'] == 'markmap')
    assert markmap_scheme['supported_aspects'] == ['16:9']
    assert markmap_scheme['default_aspect'] == '16:9'
    assert markmap_scheme['variants'][0]['id'] == 'mindmap'

    draft = short_draft(client, ip)
    queued = client.post('/api/assets/pixel', data={
        'draft_id': draft['id'],
        'version': draft['version'],
        'voice': 'male',
        'scheme': 'pixel',
        'variant': 'quest',
        'aspect_ratio': '16:9',
        'quality': 'refined',
        'prompt': '开场突出痛点，中间用横版闯关展示三个步骤，节奏紧凑一些',
    })
    assert queued.status_code == 202, queued.text
    job = queued.json()
    assert job['aspect_ratio'] == '16:9'
    assert job['quality'] == 'refined'


@pytest.mark.skipif(not all(shutil.which(c) for c in ('ffmpeg', 'ffprobe')), reason='ffmpeg/ffprobe required')
def test_pixel_16x9_native_renders_all_rich_layouts(tmp_path):
    narration = tmp_path / 'narration.wav'
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=4.8',
         '-ac', '1', '-ar', '16000', str(narration)],
        check=True, timeout=10,
    )
    captions = [
        [0.0, 1.2, '对比两种做法差距非常大。'],
        [1.2, 2.4, '转化率从 20% 提升到 85%。'],
        [2.4, 3.6, '从痛点出发走过三关达成信任。'],
        [3.6, 4.8, '记住核心公式让获客更稳定。'],
    ]
    (tmp_path / 'captions.json').write_text(json.dumps(captions, ensure_ascii=False), encoding='utf-8')
    sb = enrich_storyboard({
        'source': 'ai_storyboard',
        'beats': [
            {'start': 0.0, 'end': 1.2, 'layout': 'compare', 'headline': '两种做法对比', 'text': captions[0][2],
             'compare': {'left_title': '旧做法', 'left_body': '干讲参数', 'right_title': '新做法', 'right_body': '场景图解', 'verdict': '转化翻倍'}},
            {'start': 1.2, 'end': 2.4, 'layout': 'bars', 'headline': '实测数据对比', 'text': captions[1][2],
             'bars': [{'label': '旧版', 'value': 20, 'max': 100, 'value_text': '20%', 'tone': 'warn'},
                      {'label': '新版', 'value': 85, 'max': 100, 'value_text': '85%', 'tone': 'accent'}]},
            {'start': 2.4, 'end': 3.6, 'layout': 'journey', 'headline': '三关通关路线', 'text': captions[2][2],
             'landmarks': ['痛点', '方案', '信任'], 'level_up': True},
            {'start': 3.6, 'end': 4.8, 'layout': 'formula', 'headline': '核心获客公式', 'text': captions[3][2],
             'formula': {'parts': [{'text': '痛点', 'role': 'term'}, {'text': '+', 'role': 'op'}, {'text': '图解', 'role': 'term'}, {'text': '=', 'role': 'op'}, {'text': '咨询', 'role': 'res'}]}},
        ],
    }, '16:9 像素完全体测试', ''.join(c[2] for c in captions), captions)
    (tmp_path / 'storyboard.json').write_text(json.dumps(sb, ensure_ascii=False), encoding='utf-8')
    manifest = tmp_path / 'job.json'
    manifest.write_text(json.dumps({
        'title': '16:9 像素完全体测试', 'body': ''.join(c[2] for c in captions),
        'scheme': 'pixel', 'variant': 'arcade', 'aspect_ratio': '16:9', 'external_covers': True, 'prompt': '',
    }, ensure_ascii=False), encoding='utf-8')

    proc = subprocess.run(
        [sys.executable, str(ROOT / 'scripts' / 'pixel_video.py'), '--manifest', str(manifest), '--skill-dir', str(ROOT)],
        capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    info = json.loads(subprocess.check_output(
        ['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(tmp_path / 'video.mp4')], text=True,
    ))
    v = next(s for s in info['streams'] if s['codec_type'] == 'video')
    assert (v['width'], v['height']) == (1920, 1080)
    meta = json.loads((tmp_path / 'pixel-render.json').read_text(encoding='utf-8'))
    assert meta['aspect_ratio'] == '16:9'
    assert meta['storyboard_source'] == 'ai_storyboard'


def test_lanshu_builtin_renders_rich_layouts_with_audio_bed(tmp_path):
    wav = tmp_path / 'narration.wav'
    with wave.open(str(wav), 'wb') as wf:
        wf.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        wf.writeframes(b'\x00\x00' * 16000 * 3)
    captions = [[0.0, 1.0, '实测数据对比'], [1.0, 2.0, '核心计算公式'], [2.0, 3.0, '逐项核对清单']]
    (tmp_path / 'captions.json').write_text(json.dumps(captions, ensure_ascii=False), encoding='utf-8')
    sb = enrich_storyboard({
        'source': 'ai_storyboard',
        'beats': [
            {'start': 0.0, 'end': 1.0, 'layout': 'bars', 'headline': '数据对比', 'text': captions[0][2],
             'bars': [{'label': 'A', 'value': 30, 'max': 100, 'value_text': '30%'}, {'label': 'B', 'value': 90, 'max': 100, 'value_text': '90%', 'tone': 'accent'}]},
            {'start': 1.0, 'end': 2.0, 'layout': 'formula', 'headline': '核心公式', 'text': captions[1][2],
             'formula': {'parts': [{'text': '保额', 'role': 'term'}, {'text': '-', 'role': 'op'}, {'text': '免赔', 'role': 'term'}, {'text': '=', 'role': 'op'}, {'text': '到手', 'role': 'res'}]}},
            {'start': 2.0, 'end': 3.0, 'layout': 'receipt', 'headline': '核对清单', 'text': captions[2][2],
             'receipt': {'header': '核对单', 'rows': [{'k': '等待期', 'v': '90天'}, {'k': '免赔额', 'v': '1万元'}], 'total': '全部确认'}},
        ],
    }, '内置富版式测试', ''.join(c[2] for c in captions), captions)
    out = lanshu_builtin.render_builtin_lanshu(
        tmp_path, {'title': '内置富版式测试', 'body': '测试', 'variant': 'editorial', 'prompt': ''},
        sb, width=640, height=360, fps=10, include_outro=False,
    )
    assert out.is_file() and out.stat().st_size > 2000
    meta = json.loads((tmp_path / 'lanshu-render.json').read_text(encoding='utf-8'))
    assert meta['lanshu_engine'] == 'builtin_pillow'
    assert (tmp_path / 'builtin-sfx.wav').is_file()
