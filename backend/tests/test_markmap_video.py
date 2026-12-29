"""Tests for Markmap Explainer Video skill integration, unified 16:9 aspect lock, and runtime health."""
from __future__ import annotations

import json
from pathlib import Path

from backend.app import pixel_media
from backend.tests.test_pixel_media import UNIFIED_AUDIO_SETTINGS, env, short_draft
from scripts.markmap_runtime import (
    build_default_outline,
    build_storyboard_from_layout,
    captions_to_timing,
    sanitize_outline_md,
)
from scripts.video_schemes import DEFAULT_ASPECT_RATIO, STYLES, VALID_ASPECT_RATIOS, catalog, normalize_aspect_ratio


def test_unified_16x9_aspect_ratio_and_markmap_in_catalog():
    assert 'markmap' in STYLES
    assert 'mindmap' in STYLES['markmap']
    for scheme_id in ('pixel', 'lanshu', 'markmap', 'framevideo'):
        assert VALID_ASPECT_RATIOS[scheme_id] == ('16:9',)
        assert DEFAULT_ASPECT_RATIO[scheme_id] == '16:9'
        assert normalize_aspect_ratio(scheme_id, '9:16') == '16:9'
        assert normalize_aspect_ratio(scheme_id, '16:9') == '16:9'
        assert normalize_aspect_ratio(scheme_id, '') == '16:9'

    items = catalog(framevideo_available=True)
    by_id = {s['id']: s for s in items}
    assert set(by_id) == {'pixel', 'lanshu', 'markmap', 'flat', 'framevideo'}
    for s in items:
        assert s['aspect'] == '16:9'
        assert s['supported_aspects'] == ['16:9']
        assert s['default_aspect'] == '16:9'


def test_markmap_outline_sanitizer_strips_markdown_and_adds_calibrated_frontmatter():
    raw = """```markdown
# **重疾险**赔的不是`病名`
## 一、[核心逻辑](https://example.com)
- 一个确诊到账 **50 万**
- 一个保单被解除
```"""
    cleaned = sanitize_outline_md(raw)
    assert 'theme: cards' in cleaned
    assert 'colorDepth: 2' in cleaned
    assert '**' not in cleaned
    assert '`' not in cleaned
    assert 'https://' not in cleaned
    assert '# 重疾险赔的不是病名' in cleaned
    assert '- 一个确诊到账 50 万' in cleaned


def test_markmap_storyboard_solver_prevents_overlaps_cross_shots_and_third_party_badge():
    layout = {
        'bounds': {'x': 0, 'y': 0, 'w': 900, 'h': 500},
        'nodes': [
            {'i': 0, 'text': '家庭保障三层配置', 'depth': 0, 'parent': -1, 'children': [1, 4]},
            {'i': 1, 'text': '一、百万医疗险', 'depth': 1, 'parent': 0, 'children': [2, 3]},
            {'i': 2, 'text': '报销大额住院费', 'depth': 2, 'parent': 1, 'children': []},
            {'i': 3, 'text': '不赔既往症免责', 'depth': 2, 'parent': 1, 'children': []},
            {'i': 4, 'text': '二、重疾险给付', 'depth': 1, 'parent': 0, 'children': [5]},
            {'i': 5, 'text': '确诊到账 50 万', 'depth': 2, 'parent': 4, 'children': []},
        ],
    }
    timing = {
        'sr': 48000,
        'total': 12.0,
        'sentences': [
            {'i': 0, 'text': '第一层百万医疗险。', 'start': 0.0, 'end': 6.0,
             'clauses': [{'text': '第一层百万医疗险。', 'start': 0.0, 'end': 6.0, 'dur': 6.0}]},
            {'i': 1, 'text': '第二层重疾险到账50万。', 'start': 6.0, 'end': 12.0,
             'clauses': [{'text': '第二层重疾险到账50万。', 'start': 6.0, 'end': 12.0, 'dur': 6.0}]},
        ],
    }
    # Without owner_persona, badge MUST be disabled (never hardcoded third-party info!)
    sb = build_storyboard_from_layout(layout, timing, owner_persona=None)
    assert sb['badge'] is False
    assert sb['audio'] == {'bgm': False, 'sfx': False}
    assert sb['subtitles']['enabled'] is True
    assert len(sb['shots']) >= 3
    assert len(sb['strokes']) >= 2

    # Verify zero overlap and zero cross-shot violations
    shots = sb['shots']
    strokes = sorted(sb['strokes'], key=lambda s: s['at']['t'])
    for i, st in enumerate(strokes):
        t0 = st['at']['t']
        t1 = t0 + st['dur']
        shot_idx = max(si for si, sh in enumerate(shots) if sh['at']['t'] <= t0)
        next_shot_t = shots[shot_idx + 1]['at']['t'] if shot_idx + 1 < len(shots) else 999.0
        assert t1 < next_shot_t, f'stroke {i} crossed next shot: {t1} >= {next_shot_t}'
        if i + 1 < len(strokes):
            assert strokes[i + 1]['at']['t'] >= t1, f'stroke {i} overlapped next stroke'

    # With owner_persona, badge uses ONLY the user's own persona
    sb_persona = build_storyboard_from_layout(layout, timing, owner_persona={'name': '张伟', 'role': '家庭保障顾问'})
    assert isinstance(sb_persona['badge'], dict)
    assert sb_persona['badge']['name'] == '张伟'
    assert sb_persona['badge']['role'] == '家庭保障顾问'
    assert sb_persona['badge']['license_no'] == ''


def test_markmap_enqueue_and_config_endpoints(env, monkeypatch):
    app, client, ip, _ = env
    monkeypatch.setattr(pixel_media, 'render_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'lanshu_engine_mode', lambda: 'hyperframes')
    monkeypatch.setattr(pixel_media, 'markmap_runtime_ready', lambda: True)
    monkeypatch.setattr(pixel_media, 'pixel_word_align_ready', lambda: True)
    assert client.put('/api/settings', json={
        'pixel_media': {'enabled': True},
        'minimax_tts': UNIFIED_AUDIO_SETTINGS,
    }).is_success

    cfg = client.get('/api/assets/pixel/config').json()
    assert cfg['markmap_ready'] is True
    assert cfg['diagnostics']['markmap_ready'] is True
    mm_scheme = next(s for s in cfg['schemes'] if s['id'] == 'markmap')
    assert mm_scheme['variants'][0]['id'] == 'mindmap'
    assert mm_scheme['variants'][0]['available'] is True

    draft = short_draft(client, ip)
    queued = client.post('/api/assets/pixel', data={
        'draft_id': draft['id'],
        'version': draft['version'],
        'voice': 'male',
        'scheme': 'markmap',
        'variant': 'mindmap',
        'aspect_ratio': '9:16',  # must still lock to 16:9!
        'quality': 'ai',
    })
    assert queued.status_code == 202, queued.text
    job = queued.json()
    assert job['scheme'] == 'markmap'
    assert job['variant'] == 'mindmap'
    assert job['aspect_ratio'] == '16:9'
