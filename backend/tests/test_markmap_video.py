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


def test_whisper_forced_alignment_snaps_drifted_captions_with_homophones():
    from scripts.markmap_runtime import align_cues_with_whisper_words

    # Linearly drifted TTS cues (way off from actual speech!)
    drifted_cues = [
        {'start': 0.0, 'end': 8.0, 'text': '今天拿大黄蜂18号全能版举例，'},
        {'start': 8.0, 'end': 16.0, 'text': '用白血病把八笔钱算清楚。'},
        {'start': 16.0, 'end': 24.0, 'text': '先说方案，孩子0岁投保，保额50万。'},
    ]
    # Real Whisper word timestamps (with homophones 大皇峰 / 白雪病 / 凌碎)
    whisper_words = [
        [5.0, 5.5, '今天'], [5.5, 5.8, '拿'], [5.8, 6.4, '大皇峰'], [6.4, 6.9, '18号'],
        [6.9, 7.3, '全能'], [7.3, 7.6, '举例'],
        [7.7, 8.0, '用'], [8.0, 8.6, '白雪病'], [8.6, 9.0, '把八笔'], [9.0, 9.9, '算清楚'],
        [10.0, 10.7, '先说方案'], [10.7, 11.4, '孩子凌碎'], [11.4, 12.1, '投保'],
        [12.1, 13.1, '保额50万'],
    ]
    aligned, ok = align_cues_with_whisper_words(drifted_cues, whisper_words, audio_dur=14.0)
    assert ok is True
    # Cue 1 ("用白血病...") must snap near ~7.7-9.9s (NOT 8.0-16.0s!)
    assert 7.2 <= aligned[1]['start'] <= 8.2
    assert 9.4 <= aligned[1]['end'] <= 10.2
    # Cue 2 ("先说方案...") must snap near ~10.0-13.1s (NOT 16.0-24.0s!)
    assert 9.8 <= aligned[2]['start'] <= 10.4
    assert 12.7 <= aligned[2]['end'] <= 13.5


def test_wing_aware_2d_collision_solver_and_zero_truncation_and_no_orphan_nums():
    from scripts.markmap_runtime import (
        _complete_short_phrase,
        _outer_stroke_box,
        _rects_overlap,
        _sanitize_and_solve_storyboard,
    )

    # 1. Zero mid-word truncation
    assert _complete_short_phrase('特定疾病移植金', max_len=5) == ''
    assert _complete_short_phrase('这笔不只针对白血病', max_len=5) == ''
    assert _complete_short_phrase('最高108%，给付54万', max_len=6) == '最高108%'
    assert _complete_short_phrase('疾病关爱金', max_len=7) == '疾病关爱金'

    # 2. Realistic two-sided layout: root at x=600, right wing at x=800..1150, left wing at x=100..450
    layout = {
        'bounds': {'x': 80, 'y': 0, 'w': 1150, 'h': 320},
        'nodes': [
            {'i': 0, 'text': '少儿重疾理赔总额', 'depth': 0, 'parent': -1, 'children': [1, 7],
             'cardRect': {'x': 560, 'y': 140, 'w': 150, 'h': 32}},
            # Right wing branch
            {'i': 1, 'text': '二、逐笔拆解', 'depth': 1, 'parent': 0, 'children': [2, 5],
             'cardRect': {'x': 770, 'y': 60, 'w': 120, 'h': 32}},
            {'i': 2, 'text': '疾病关爱金', 'depth': 2, 'parent': 1, 'children': [3, 4],
             'cardRect': {'x': 940, 'y': 20, 'w': 100, 'h': 32}},
            {'i': 3, 'text': '定额50%，给付25万', 'depth': 3, 'parent': 2, 'children': [],
             'cardRect': {'x': 1090, 'y': 4, 'w': 160, 'h': 32}},
            {'i': 4, 'text': '须在30岁前符合条件', 'depth': 3, 'parent': 2, 'children': [],
             'cardRect': {'x': 1090, 'y': 42, 'w': 165, 'h': 32}},
            {'i': 5, 'text': '重度恶性肿瘤拓展金', 'depth': 2, 'parent': 1, 'children': [6],
             'cardRect': {'x': 940, 'y': 95, 'w': 155, 'h': 32}},
            {'i': 6, 'text': '仍须符合合同条款', 'depth': 3, 'parent': 5, 'children': [],
             'cardRect': {'x': 1140, 'y': 95, 'w': 145, 'h': 32}},
            # Left wing branch (leaves on far left x=90..260, parent to their RIGHT at x=330..460!)
            {'i': 7, 'text': '五、同口径对照', 'depth': 1, 'parent': 0, 'children': [8],
             'cardRect': {'x': 350, 'y': 220, 'w': 130, 'h': 32}},
            {'i': 8, 'text': '保费横向排序', 'depth': 2, 'parent': 7, 'children': [9, 10],
             'cardRect': {'x': 270, 'y': 220, 'w': 120, 'h': 32}},
            {'i': 9, 'text': '青云卫为本组最高', 'depth': 3, 'parent': 8, 'children': [],
             'cardRect': {'x': 60, 'y': 200, 'w': 150, 'h': 32}},
            {'i': 10, 'text': '两款大黄蜂不限白血病', 'depth': 3, 'parent': 8, 'children': [],
             'cardRect': {'x': 40, 'y': 238, 'w': 170, 'h': 32}},
        ],
    }
    timing = {
        'sr': 48000, 'total': 20.0,
        'sentences': [{'i': 0, 'text': '测试讲解', 'start': 0.0, 'end': 20.0,
                       'clauses': [{'text': '测试讲解', 'start': 0.0, 'end': 20.0, 'dur': 20.0}]}],
    }
    raw_sb = {
        'shots': [
            {'at': {'t': 0.0}, 'fit': 'all', 'dur': 0.0},
            {'at': {'t': 1.0}, 'fit': [1, 2, 3, 4, 5, 6], 'dur': 0.8},
            {'at': {'t': 10.0}, 'fit': [7, 8, 9, 10], 'dur': 0.8},
        ],
        'strokes': [
            # Duplicate '疾病关爱金' label + brace on exact same right margin
            {'kind': 'label', 'targets': [4], 'text': '疾病关爱金', 'place': 'right', 'at': {'t': 2.0}},
            {'kind': 'brace', 'targets': [3, 4], 'side': 'right', 'text': '疾病关爱金', 'at': {'t': 4.0}},
            # Orphan ③ without ①②
            {'kind': 'num', 'targets': [6], 'digit': '3', 'at': {'t': 6.0}},
            # Left-wing stickies erroneously placed 'right' (would smash onto parent node 8!) + stacked vertically!
            {'kind': 'sticky', 'targets': [9], 'text': '保费最高', 'place': 'right', 'at': {'t': 11.5}},
            {'kind': 'sticky', 'targets': [10], 'text': '不限白血病', 'place': 'right', 'at': {'t': 14.0}},
        ],
    }
    solved = _sanitize_and_solve_storyboard(raw_sb, layout, timing)
    strokes = solved['strokes']

    # Orphan ③ MUST be eliminated
    assert not any(s['kind'] == 'num' for s in strokes), f'orphan num survived: {strokes}'

    # Duplicate '疾病关爱金' outer text MUST appear at most once
    outer_guanai = [s for s in strokes if s['kind'] in ('label', 'brace', 'sticky') and s.get('text') == '疾病关爱金']
    assert len(outer_guanai) <= 1, f'duplicate outer text survived: {outer_guanai}'

    # Left-wing sticky MUST flip to 'left' (never 'right' over parent node 8!)
    left_stickies = [s for s in strokes if s['kind'] == 'sticky' and s['targets'][0] in (9, 10)]
    for ls in left_stickies:
        assert ls.get('place') != 'right', f'left-wing sticky was not flipped away from parent: {ls}'

    # ALL surviving outer annotations MUST have ZERO 2D overlap with ANY card AND ZERO overlap with each other
    outer_boxes = []
    card_boxes = [(n['cardRect']['x'], n['cardRect']['y'], n['cardRect']['w'], n['cardRect']['h']) for n in layout['nodes']]
    for s in strokes:
        if s['kind'] in ('mark', 'num', 'label', 'brace', 'sticky'):
            box = _outer_stroke_box(s, layout['nodes'])
            assert box is not None
            for cb in card_boxes:
                assert not _rects_overlap(box, cb, pad=2.0), f'outer stroke {s} overlaps card {cb}'
            for ob in outer_boxes:
                assert not _rects_overlap(box, ob, pad=3.0), f'outer stroke {s} overlaps another outer stroke {ob}'
            outer_boxes.append(box)


def test_markmap_clean_whiteboard_style_3line_badge_and_strict_no_downgrade():
    import pytest
    from backend.app.video_director import extract_owner_persona
    from scripts.markmap_runtime import (
        _sanitize_and_solve_storyboard,
        build_storyboard_from_layout,
        parse_timeline_warnings,
    )

    # 1. extract_owner_persona parses org & license_no cleanly from 老板说明书
    manual_text = (
        "# 张伟\n"
        "所属行业：家庭保障规划师\n"
        "所属机构：明亚保险经纪有限公司湖南分公司\n"
        "执业证号：26050043011180062023004176\n"
    )
    persona = extract_owner_persona("张伟", manual_text)
    assert persona is not None
    assert persona["name"] == "张伟"
    assert persona["org"] == "明亚保险经纪有限公司湖南分公司"
    assert persona["license_no"] == "26050043011180062023004176"

    layout = {
        "bounds": {"x": 0, "y": 0, "w": 1100, "h": 400},
        "nodes": [
            {"i": 0, "text": "大黄蜂18号八笔账", "depth": 0, "parent": -1, "children": [1]},
            {"i": 1, "text": "确诊相关的四笔", "depth": 1, "parent": 0, "children": [2, 3, 4, 5]},
            {"i": 2, "text": "首次重疾100%·50万", "depth": 2, "parent": 1, "children": []},
            {"i": 3, "text": "少儿特疾120%·60万", "depth": 2, "parent": 1, "children": []},
            {"i": 4, "text": "重疾增长金最高54万", "depth": 2, "parent": 1, "children": []},
            {"i": 5, "text": "疾病关爱金50%·25万", "depth": 2, "parent": 1, "children": []},
        ],
    }
    timing = {
        "sr": 48000,
        "total": 24.0,
        "sentences": [
            {
                "i": 0,
                "text": "第一笔首次重疾50万，第二笔少儿特疾60万。",
                "start": 0.0,
                "end": 12.0,
                "clauses": [
                    {"text": "第一笔首次重疾50万，", "start": 0.0, "end": 6.0, "dur": 6.0},
                    {"text": "第二笔少儿特疾60万。", "start": 6.0, "end": 12.0, "dur": 6.0},
                ],
            },
            {
                "i": 1,
                "text": "第三笔增长金54万，第四笔关爱金25万。",
                "start": 12.0,
                "end": 24.0,
                "clauses": [
                    {"text": "第三笔增长金54万，", "start": 12.0, "end": 18.0, "dur": 6.0},
                    {"text": "第四笔关爱金25万。", "start": 18.0, "end": 24.0, "dur": 6.0},
                ],
            },
        ],
    }

    # 2. Clean whiteboard style suppresses heavy outer clutter & honors badge_enabled=False / True
    noisy_sb = {
        "shots": [{"at": {"t": 0.0}, "fit": "all", "dur": 0.0}, {"at": {"t": 1.0}, "fit": [1, 2, 3, 4, 5], "dur": 0.8}],
        "strokes": [
            {"kind": "sticky", "targets": [2], "text": "重点一", "place": "right", "at": {"t": 2.0}},
            {"kind": "label", "targets": [3], "text": "重点二", "place": "right", "at": {"t": 5.0}},
            {"kind": "sticky", "targets": [4], "text": "重点三", "place": "right", "at": {"t": 8.0}},
            {"kind": "mark", "shape": "star", "targets": [5], "at": {"t": 11.0}},
            {"kind": "arrow", "from": 2, "to": 3, "at": {"t": 14.0}},
        ],
    }
    clean_off = _sanitize_and_solve_storyboard(
        noisy_sb, layout, timing, owner_persona=persona, markmap_style="clean", badge_enabled=False,
    )
    assert clean_off["badge"] is False
    outer_cnt = sum(1 for s in clean_off["strokes"] if s["kind"] in ("sticky", "label", "brace", "mark", "num", "arrow"))
    assert outer_cnt == 0, f"Clean whiteboard style must stay 100% card-internal: {clean_off['strokes']}"

    clean_on = _sanitize_and_solve_storyboard(
        noisy_sb, layout, timing, owner_persona=persona, markmap_style="clean", badge_enabled=True,
    )
    assert isinstance(clean_on["badge"], dict)
    assert clean_on["badge"]["org"] == "明亚保险经纪有限公司湖南分公司"
    assert clean_on["badge"]["license_no"] == "26050043011180062023004176"

    # 3. Strict anti-downgrade raises RuntimeError when ai_plan missing and allow_rule_fallback=False
    with pytest.raises(RuntimeError, match="禁止静默降级"):
        build_storyboard_from_layout(layout, timing, ai_plan=None, allow_rule_fallback=False)

    # 4. Timeline warning parser accurately catches WARN counts
    cnt, lines = parse_timeline_warnings("[WARN 重叠] #2 与 #3 重叠\nvideoDuration 12.5 shots 4 strokes 10 warnings 1\n")
    assert cnt == 1 and len(lines) == 1
    cnt0, lines0 = parse_timeline_warnings("videoDuration 12.5 shots 4 strokes 10 warnings 0\n")
    assert cnt0 == 0 and lines0 == []


def test_draft_first_custom_audio_and_srt_ingestion_and_single_line_clauses(tmp_path):
    import wave
    from scripts.markmap_runtime import draft_text_to_clauses, ingest_custom_audio_and_srt

    # 1. Crisp single-line <=18 char clause splitting without breaking numbers
    body = "爸妈过了60岁，每人每年2000元买百万医疗险够不够？保终身，分30年交，总保费3311.5元。"
    clauses = draft_text_to_clauses(body, max_chars=18)
    assert len(clauses) >= 4
    assert all(len(c) <= 18 for c in clauses), clauses
    assert any("3311.5元" in c for c in clauses), clauses

    # 2. Synthesize a 4s mono WAV + SRT with ASR typo ("大皇峰18号") & verify draft copy fixes wording while preserving SRT timestamps!
    wav_in = tmp_path / "voice.wav"
    with wave.open(str(wav_in), "wb") as wf:
        wf.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wf.writeframes(b"\x00\x05" * (16000 * 4))

    srt_in = tmp_path / "voice.srt"
    srt_in.write_text(
        "1\n00:00:00,200 --> 00:00:02,000\n今天拆解大皇峰18号全能版，\n\n"
        "2\n00:00:02,100 --> 00:00:03,800\n保终身30年交保额50万。\n",
        encoding="utf-8",
    )
    draft_body = "今天拆解大黄蜂18号全能版，保终身30年交保额50万。"
    work_srt = tmp_path / "work_srt"
    out_wav, caps, meta = ingest_custom_audio_and_srt(
        wav_in, srt_path=srt_in, draft_body=draft_body, use_draft_script=True, work_dir=work_srt,
    )
    assert out_wav.is_file()
    assert meta["timing_source"] == "custom_srt_draft_refined"
    assert meta["draft_refined"] is True
    joined_caps = "".join(c[2] for c in caps)
    assert "大黄蜂18号全能版" in joined_caps
    assert "大皇峰" not in joined_caps
    assert caps[0][0] <= 0.4 and caps[-1][1] >= 3.4
    assert (work_srt / "narration.srt").is_file()

    # 3. MP3/WAV ONLY (no SRT) with approved draft copy passed as parameter -> builds proportional/aligned clauses cleanly!
    work_only = tmp_path / "work_only"
    out_wav2, caps2, meta2 = ingest_custom_audio_and_srt(
        wav_in, srt_path=None, draft_body=draft_body, use_draft_script=True, work_dir=work_only, use_whisper=False,
    )
    assert out_wav2.is_file()
    assert meta2["timing_source"] == "custom_audio_draft_proportional"
    assert len(caps2) >= 2
    assert (work_only / "narration.srt").is_file()


def test_markmap_custom_audio_outline_preview_and_deliverables_api(env, monkeypatch):
    app, client, ip, _ = env
    monkeypatch.setattr(pixel_media, "render_ready", lambda: True)
    monkeypatch.setattr(pixel_media, "lanshu_engine_mode", lambda: "hyperframes")
    monkeypatch.setattr(pixel_media, "markmap_runtime_ready", lambda: True)
    monkeypatch.setattr(pixel_media, "pixel_word_align_ready", lambda: True)
    assert client.put("/api/settings", json={
        "pixel_media": {"enabled": True},
        "minimax_tts": UNIFIED_AUDIO_SETTINGS,
    }).is_success

    draft = short_draft(client, ip)
    # The preview must not present a rule outline as a model-generated one.
    monkeypatch.setattr(pixel_media, "llm_director_ready", lambda _: False)
    blocked = client.post("/api/assets/pixel/markmap-outline-preview", json={
        "draft_id": draft["id"], "version": draft["version"],
    })
    assert blocked.status_code == 409
    monkeypatch.setattr(pixel_media, "llm_director_ready", lambda _: True)
    monkeypatch.setattr(pixel_media, "direct_markmap_outline", lambda *a, **kw:
                        sanitize_outline_md("# 核对清单\n## 要点\n- 材料\n## 操作\n- 确认"))
    # 1. Pre-render outline preview endpoint works
    prev = client.post("/api/assets/pixel/markmap-outline-preview", json={
        "draft_id": draft["id"],
        "version": draft["version"],
        "prompt": "结构紧凑",
    })
    assert prev.status_code == 200, prev.text
    prev_data = prev.json()
    assert "theme: cards" in prev_data["outline_md"]
    assert prev_data["node_count"] >= 3

    # 2. Enqueue Markmap with custom_audio (MP3 + SRT) + draft-first + clean whiteboard + 3-line badge + custom outline
    import io, wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wf.writeframes(b"\x00\x05" * 16000)
    srt_bytes = "1\n00:00:00,000 --> 00:00:01,000\n先确认保障责任。\n".encode("utf-8")

    queued = client.post(
        "/api/assets/pixel",
        data={
            "draft_id": draft["id"],
            "version": str(draft["version"]),
            "voice": "custom_audio",
            "scheme": "markmap",
            "variant": "mindmap",
            "use_draft_script": "true",
            "markmap_style": "clean",
            "markmap_badge_enabled": "true",
            "markmap_badge_org": "明亚保险经纪",
            "markmap_badge_license": "2605004301118006",
            "custom_outline_md": prev_data["outline_md"],
        },
        files={
            "custom_audio": ("recording.wav", buf.getvalue(), "audio/wav"),
            "custom_srt": ("recording.srt", srt_bytes, "text/plain"),
        },
    )
    assert queued.status_code == 202, queued.text
    job = queued.json()
    assert job["voice"] == "custom_audio"
    assert job["markmap_style"] == "clean"
    assert job["markmap_badge_enabled"] is True
    assert job["markmap_badge_org"] == "明亚保险经纪"
    assert job["markmap_badge_license"] == "2605004301118006"
    assert job["custom_audio_name"] == "recording.wav"
    assert job["custom_srt_name"] == "recording.srt"

    # 3. Simulate completion with deliverables and verify download endpoints + job_view metadata
    def fake_generate(work, payload, stage, **_kwargs):
        assert payload["voice"] == "custom_audio"
        assert payload["use_draft_script"] is True
        assert payload["markmap_style"] == "clean"
        assert payload["owner_persona"]["org"] == "明亚保险经纪"
        assert payload["owner_persona"]["license_no"] == "2605004301118006"
        (work / "video.mp4").write_bytes(b"mp4-data")
        (work / "cover-portrait.png").write_bytes(b"\x89PNG\r\n\x1a\np")
        (work / "cover-landscape.png").write_bytes(b"\x89PNG\r\n\x1a\nl")
        (work / "mindmap.html").write_text("<html><body>markmap</body></html>", encoding="utf-8")
        (work / "mindmap-overview.png").write_bytes(b"\x89PNG\r\n\x1a\nov")
        (work / "narration.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n测试\n", encoding="utf-8")
        (work / "markmap-render.json").write_text(json.dumps({
            "lanshu_engine": "markmap",
            "storyboard_source": "ai_markmap_storyboard",
            "timing": "custom_srt_draft_refined",
            "qa": {"timeline_warnings": 0, "preview_frame_count": 5, "vlm_qa_used": True, "vlm_qa_passed": True},
        }), encoding="utf-8")

    monkeypatch.setattr(pixel_media, "generate", fake_generate)
    assert pixel_media.run_once(app)

    res_job = client.get("/api/assets/pixel", params={"draft_id": draft["id"], "version": draft["version"]}).json()["job"]
    assert res_job["status"] == "ready"
    assert res_job["markmap_deliverables"]["mindmap_html"] is True
    assert res_job["markmap_deliverables"]["mindmap_overview"] is True
    assert res_job["markmap_deliverables"]["narration_srt"] is True
    assert res_job["markmap_qa"]["timeline_warnings"] == 0

    assert client.get(f"/api/assets/pixel/{job['id']}/mindmap_html").status_code == 200
    assert client.get(f"/api/assets/pixel/{job['id']}/mindmap_overview").status_code == 200
    assert client.get(f"/api/assets/pixel/{job['id']}/narration_srt?download=1").status_code == 200
    assert client.get(f"/api/assets/pixel/{job['id']}/markmap_outline?download=1").status_code == 200


def test_markmap_solver_enforces_opening_cut_anti_stall_and_in_frame_strokes():
    from scripts.markmap_runtime import _sanitize_and_solve_storyboard

    # 3-chapter mindmap (nodes 0..12)
    nodes = [
        {"i": 0, "depth": 0, "parent": -1, "text": "居民养老险提前交2027", "children": [1, 5, 9]},
        {"i": 1, "depth": 1, "parent": 0, "text": "一、先看是否开放", "children": [2, 3, 4]},
        {"i": 2, "depth": 2, "parent": 1, "text": "2027年度缴费通道", "children": []},
        {"i": 3, "depth": 2, "parent": 1, "text": "多数地区未提前开放", "children": []},
        {"i": 4, "depth": 2, "parent": 1, "text": "以当地社保公告为准", "children": []},
        {"i": 5, "depth": 1, "parent": 0, "text": "二、付款前核对四项", "children": [6, 7, 8]},
        {"i": 6, "depth": 2, "parent": 5, "text": "参保人姓名与险种", "children": []},
        {"i": 7, "depth": 2, "parent": 5, "text": "缴费年度选2027年", "children": []},
        {"i": 8, "depth": 2, "parent": 5, "text": "确认缴费档次金额", "children": []},
        {"i": 9, "depth": 1, "parent": 0, "text": "三、页面未显示怎么办", "children": [10, 11, 12]},
        {"i": 10, "depth": 2, "parent": 9, "text": "未显示不代表不能交", "children": []},
        {"i": 11, "depth": 2, "parent": 9, "text": "不要用其他年份顶替", "children": []},
        {"i": 12, "depth": 2, "parent": 9, "text": "拨打12333核实口径", "children": []},
    ]
    timing = {
        "total": 48.0,
        "sentences": [
            {"i": 0, "start": 0.0, "end": 6.0, "clauses": [
                {"start": 0.0, "end": 2.8, "text": "居民养老险能提前交2027吗？"},
                {"start": 2.8, "end": 6.0, "text": "先看当地2027年度缴费通道开放没。"},
            ]},
            {"i": 1, "start": 6.0, "end": 26.0, "clauses": [
                {"start": 6.0, "end": 12.0, "text": "多数地区不会提前开放，以当地社保公告为准。"},
                {"start": 12.0, "end": 19.0, "text": "付款前一定要核对参保人姓名与险种。"},
                {"start": 19.0, "end": 26.0, "text": "再看缴费年度是不是2027年以及档次金额。"},
            ]},
            {"i": 2, "start": 26.0, "end": 48.0, "clauses": [
                {"start": 26.0, "end": 34.0, "text": "如果支付宝页面未显示，不代表不能交。"},
                {"start": 34.0, "end": 42.0, "text": "千万不要用其他年份顶替缴费。"},
                {"start": 42.0, "end": 48.0, "text": "直接拨打12333核实当地口径。"},
            ]},
        ],
    }
    # Deliberately broken AI storyboard reproducing V1/V3 failures:
    # - shots[1] delayed until 25.6s (25s frozen opening!)
    # - stroke targeting node 11 while camera only fits [1,2,3,4] (off-screen!)
    broken_sb = {
        "shots": [
            {"at": {"t": 0.0}, "fit": "all", "dur": 0.0},
            {"at": {"t": 25.6}, "fit": [1, 2, 3, 4], "dur": 0.9},
            {"at": {"t": 44.0}, "fit": "all", "dur": 1.0},
        ],
        "strokes": [
            {"kind": "highlight", "targets": [11], "at": {"t": 27.5}},
        ],
    }
    solved = _sanitize_and_solve_storyboard(broken_sb, {"nodes": nodes}, timing, markmap_style="clean")
    shots = solved["shots"]
    strokes = solved["strokes"]

    # 1. Opening panorama MUST cut to a focus shot within <= 4.5s
    assert len(shots) >= 4
    assert shots[0]["fit"] == "all"
    assert shots[1]["fit"] != "all"
    assert shots[1]["at"]["t"] <= 4.5

    # 2. First stroke MUST start within <= 5.2s and NO non-closing shot stalls > 10.5s
    assert strokes and strokes[0]["at"]["t"] <= 5.2
    for idx in range(len(shots)):
        if idx == len(shots) - 1 and shots[idx]["fit"] == "all":
            continue
        end_t = shots[idx + 1]["at"]["t"] if idx + 1 < len(shots) else 48.0
        assert (end_t - shots[idx]["at"]["t"]) <= 10.6, f"Shot {idx} stalled for {end_t - shots[idx]['at']['t']}s"

    # 3. 100% of strokes MUST target nodes inside the active shot's visible `fit`!
    for st in strokes:
        st_t = st["at"]["t"]
        active = shots[0]
        for sh in shots:
            if sh["at"]["t"] <= st_t + 1e-6:
                active = sh
        if active["fit"] != "all":
            tids = [st["from"], st["to"]] if st["kind"] == "arrow" else st["targets"]
            assert all(tid in active["fit"] for tid in tids), f"Off-screen stroke {st} outside {active}"


def test_markmap_pruner_and_best_effort_qa_contract():
    from scripts.markmap_runtime import prune_markmap_storyboard_clutter, valid_preview_report

    layout = {
        "nodes": [
            {"i": 0, "text": "爸妈摔一跤哪张保单能赔", "depth": 0, "parent": -1, "children": [1, 2]},
            {"i": 1, "text": "门诊拍片先看意外险", "depth": 1, "parent": 0, "children": []},
            {"i": 2, "text": "大额住院看百万医疗", "depth": 1, "parent": 0, "children": []},
        ],
    }
    timing = {"total": 20.0, "sentences": []}
    sb = {
        "shots": [{"at": {"t": 0.0}, "fit": "all", "dur": 0.0}],
        "strokes": [
            {"kind": "sticky", "targets": [1], "text": "先查意外医疗", "at": {"t": 5.0}},
            {"kind": "arrow", "from": 1, "to": 2, "at": {"t": 8.0}},
            {"kind": "highlight", "targets": [2], "kw": "百万医疗", "at": {"t": 12.0}},
        ],
    }
    pruned = prune_markmap_storyboard_clutter(
        sb, layout, timing, issues=[{"timecode": "00:05", "problem": "便签偏挤"}], strip_all_outer=False,
    )
    assert all(st["kind"] in ("highlight", "underline", "circle", "strike") for st in pruned["strokes"])

    # Strict bool still rejects forged strings & un-repaired failures, while allowing verified best-effort repairs
    base = {"pre_render_qa_done": True, "timeline_warnings": 0, "preview_frames": [{"time": 1.0}], "vlm_qa_used": True}
    assert not valid_preview_report({**base, "vlm_qa_passed": "false", "qa_best_effort": True, "auto_repaired": True})
    assert not valid_preview_report({**base, "vlm_qa_passed": False})
    assert valid_preview_report({**base, "vlm_qa_passed": False, "qa_best_effort": True, "auto_repaired": True})


def test_markmap_whisper_alignment_normalizes_traditional_and_numerals_without_script_prompt(tmp_path, monkeypatch):
    from scripts import markmap_runtime

    # 1. Traditional Chinese & Arabic numerals must align cleanly against Simplified Chinese script
    cues = [
        {"start": 0.0, "end": 3.0, "text": "家庭医疗险看哪三条底线"},
        {"start": 3.0, "end": 7.0, "text": "六十岁后续保和院外买药都要核对"},
    ]
    whisper_words = [
        [0.0, 0.9, "家庭"], [0.9, 1.8, "醫療險"], [1.8, 2.5, "看哪3條"], [2.5, 3.1, "底線"],
        [3.2, 4.1, "60歲後"], [4.1, 5.0, "續保和"], [5.0, 6.0, "院外買藥"], [6.0, 6.9, "都要核對"],
    ]
    aligned, ok, ratio = markmap_runtime.align_cues_with_whisper_words_detailed(cues, whisper_words, 7.2)
    assert ok is True
    assert ratio >= 0.90
    assert aligned[0]["start"] <= 0.2
    assert aligned[1]["end"] >= 6.5

    # 2. prepare_markmap_video_inputs MUST pass generic simplified-Chinese hint, NEVER verbatim opening script
    seen_prompts: list[str] = []

    def fake_whisper(wav, dur, *, work_dir=None, initial_prompt=""):
        seen_prompts.append(initial_prompt)
        return whisper_words

    monkeypatch.setattr(markmap_runtime, "_offline_whisper_words", fake_whisper)
    import wave
    nar = tmp_path / "narration.wav"
    with wave.open(str(nar), "wb") as wf:
        wf.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wf.writeframes(b"\x00\x00" * (16000 * 7))
    video_dir = tmp_path / "video"
    audio_dir = tmp_path / "audio"
    markmap_runtime.captions_to_timing(
        [[0.0, 3.0, "家庭医疗险看哪三条底线"], [3.0, 7.0, "六十岁后续保和院外买药都要核对"]],
        nar,
        video_dir,
        audio_dir,
        use_whisper=True,
        work_dir=tmp_path,
    )
    assert len(seen_prompts) == 1
    assert "家庭医疗险" not in seen_prompts[0]
    assert "简体中文" in seen_prompts[0]




