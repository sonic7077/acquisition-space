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


def test_markmap_storyboard_aligns_unequal_audio_chapters_and_uses_rich_primitives():
    # Chapter 1 is short (6s), Chapter 2 is very long with 2 sub-groups (32s), Chapter 3 is short (10s) -> total 48s
    layout = {
        'bounds': {'x': 0, 'y': 0, 'w': 1200, 'h': 700},
        'nodes': [
            {'i': 0, 'text': '爸妈医疗险为什么要分开报', 'depth': 0, 'parent': -1, 'children': [1, 4, 13]},
            {'i': 1, 'text': '一、核心结论先看', 'depth': 1, 'parent': 0, 'children': [2, 3]},
            {'i': 2, 'text': '免赔额分开独立计算', 'depth': 2, 'parent': 1, 'children': []},
            {'i': 3, 'text': '别盲目合并报销踩坑', 'depth': 2, 'parent': 1, 'children': []},
            {'i': 4, 'text': '二、分开报销三大原因', 'depth': 1, 'parent': 0, 'children': [5, 9]},
            {'i': 5, 'text': '免赔额门槛差异', 'depth': 2, 'parent': 4, 'children': [6, 7, 8]},
            {'i': 6, 'text': '百万医疗1万免赔额', 'depth': 3, 'parent': 5, 'children': []},
            {'i': 7, 'text': '小额住院0免赔补缺口', 'depth': 3, 'parent': 5, 'children': []},
            {'i': 8, 'text': '顺序搞错白花钱', 'depth': 3, 'parent': 5, 'children': []},
            {'i': 9, 'text': '理赔材料与续保影响', 'depth': 2, 'parent': 4, 'children': [10, 11, 12]},
            {'i': 10, 'text': '发票原件先报社保', 'depth': 3, 'parent': 9, 'children': []},
            {'i': 11, 'text': '再走商保结算单分割', 'depth': 3, 'parent': 9, 'children': []},
            {'i': 12, 'text': '不影响明年保证续保', 'depth': 3, 'parent': 9, 'children': []},
            {'i': 13, 'text': '三、落地操作建议', 'depth': 1, 'parent': 0, 'children': [14, 15]},
            {'i': 14, 'text': '优先保留住院清单发票', 'depth': 2, 'parent': 13, 'children': []},
            {'i': 15, 'text': '按顺序提交省心省钱', 'depth': 2, 'parent': 13, 'children': []},
        ],
    }
    clauses_raw = [
        # Intro + Chapter 1 (~0.0 to 7.0s)
        (0.0, 2.2, '爸妈医疗险为什么要分开报？'),
        (2.2, 4.6, '核心结论是免赔额分开独立计算，'),
        (4.6, 7.0, '千万别盲目合并报销踩坑！'),
        # Chapter 2 sub-group 1 (~7.0 to 23.0s)
        (7.0, 10.2, '先看分开报销的三大原因里的免赔额门槛差异，'),
        (10.2, 13.4, '百万医疗有1万免赔额门槛，'),
        (13.4, 16.6, '小额住院0免赔专门补缺口，'),
        (16.6, 19.8, '如果报销顺序搞错就会白花钱，'),
        (19.8, 23.0, '所以先算清免赔额非常关键。'),
        # Chapter 2 sub-group 2 (~23.0 to 39.0s)
        (23.0, 26.2, '再看理赔材料与续保影响，'),
        (26.2, 29.4, '医院发票原件一定要先报社保，'),
        (29.4, 32.6, '再拿结算单走商保分割报销，'),
        (32.6, 35.8, '这样处理完全不影响明年保证续保，'),
        (35.8, 39.0, '因此分开走流程才最稳妥。'),
        # Chapter 3 (~39.0 to 48.0s)
        (39.0, 42.0, '最后给你两条落地操作建议，'),
        (42.0, 45.0, '出院优先保留住院清单发票原件，'),
        (45.0, 48.0, '按顺序提交报销省心又省钱。'),
    ]
    timing = {
        'sr': 48000,
        'total': 48.0,
        'sentences': [
            {
                'i': idx,
                'text': txt,
                'start': st,
                'end': ed,
                'clauses': [{'text': txt, 'start': st, 'end': ed, 'dur': round(ed - st, 3)}],
            }
            for idx, (st, ed, txt) in enumerate(clauses_raw)
        ],
    }

    sb = build_storyboard_from_layout(layout, timing, owner_persona={'name': '张伟', 'role': '家庭保障顾问'})
    shots = sb['shots']
    strokes = sb['strokes']

    # 1. Camera MUST align to unequal chapter timing (Chapter 2 starts near ~6.8s, NOT 16s; Chapter 3 near ~38.8s!)
    ch2_shots = [sh for sh in shots if isinstance(sh['fit'], list) and 4 in sh['fit']]
    ch3_shots = [sh for sh in shots if isinstance(sh['fit'], list) and 13 in sh['fit']]
    assert ch2_shots and 5.0 <= ch2_shots[0]['at']['t'] <= 10.5, f'ch2 start misaligned: {shots}'
    assert ch3_shots and 35.0 <= ch3_shots[0]['at']['t'] <= 41.5, f'ch3 start misaligned: {shots}'
    # Long Chapter 2 with 2 sub-groups gets dynamic sub-branch close-up shots!
    assert len(ch2_shots) >= 3, f'expected sub-branch close-ups inside long chapter 2: {ch2_shots}'

    # 2. Dense audio-paced strokes (~15+ strokes on a 48s script) using rich variety (not just 3 fixed actions!)
    assert len(strokes) >= 13, f'expected dense strokes synced to speech, got {len(strokes)}'
    distinct_actions = {
        (f"mark_{s.get('shape')}" if s['kind'] == 'mark' else s['kind'])
        for s in strokes
    }
    assert len(distinct_actions) >= 6, f'expected >=6 distinct hand-drawn action kinds, got {distinct_actions}'
    # No generic placeholder labels like "关键点" or "核心要点"
    for s in strokes:
        assert s.get('text') not in ('核心要点', '关键点'), f'found generic hardcoded label in {s}'

    # No duplicate circled numbers on the same node or same parent branch
    seen_num_nodes: set[int] = set()
    seen_num_parent_digits: set[tuple[int, str]] = set()
    for s in strokes:
        if s['kind'] == 'num':
            nid = int(s['targets'][0])
            par = int(layout['nodes'][nid].get('parent', -1))
            digit = str(s.get('digit') or '')
            assert nid not in seen_num_nodes, f'duplicate num stroke on node {nid}: {strokes}'
            assert (par, digit) not in seen_num_parent_digits, (
                f'duplicate num digit {digit} under parent {par}: {strokes}'
            )
            seen_num_nodes.add(nid)
            seen_num_parent_digits.add((par, digit))

    # 3. Zero overlaps and zero cross-shot collisions
    ordered = sorted(strokes, key=lambda x: x['at']['t'])
    for i, st in enumerate(ordered):
        t0 = st['at']['t']
        t1 = t0 + st['dur']
        shot_idx = max(si for si, sh in enumerate(shots) if sh['at']['t'] <= t0)
        next_shot_t = shots[shot_idx + 1]['at']['t'] if shot_idx + 1 < len(shots) else 999.0
        assert t1 < next_shot_t, f'stroke {i} crossed next shot: {t1} >= {next_shot_t}'
        if i + 1 < len(ordered):
            assert ordered[i + 1]['at']['t'] >= t1, f'stroke {i} overlapped next stroke'
