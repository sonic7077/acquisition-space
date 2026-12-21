import json

import pytest


def runtime_module():
    from scripts import lanshu_runtime

    return lanshu_runtime


def test_lanshu_projects_use_all_upstream_kits_with_local_assets():
    lanshu_runtime = runtime_module()
    from scripts.video_schemes import LANSHU_STYLES

    assert set(lanshu_runtime.UPSTREAM_STYLES) == set(LANSHU_STYLES)
    assert set(lanshu_runtime.STYLE_FONTS) == set(LANSHU_STYLES)
    assert len(set(lanshu_runtime.UPSTREAM_STYLES.values())) == 10
    assert 'cinematic' not in lanshu_runtime.UPSTREAM_STYLES
    assert 'clay' not in lanshu_runtime.UPSTREAM_STYLES
    font_css = '@font-face { font-family: "Noto Sans SC"; src: url("assets/fonts/sans/local.woff2"); }'
    for name, kit in lanshu_runtime.UPSTREAM_STYLES.items():
        source = lanshu_runtime.SOURCES / 'kits' / kit / 'index.html'
        html = lanshu_runtime.local_html(source.read_text(), 9.5, 7.25, name, font_css, large_captions=True)
        assert 'https://cdn.jsdelivr.net' not in html
        assert 'data-duration="9.50000"' in html
        assert 'data-duration="7.25000"' in html
        assert 'lib/kit/kit.js' in html
        assert 'data-composition-id="main"' in html
        assert font_css in html
        assert 'upstream-style' in html
    assert lanshu_runtime.STYLE_FONTS['notebook'] == ('xiaowei', 'long-cang', 'caveat')


def test_lanshu_story_uses_approved_timing_and_closing_line():
    make_story = runtime_module().make_story
    captions = [[0.0, 1.5, '先看保障。'], [1.6, 3.0, '然后核对合同。'], [3.2, 4.1, '最后再决定。']]
    storyboard = {'beats': [{'start': 1.6, 'end': 3.0, 'label': '核对合同', 'cue': '合同', 'kind': 'steps', 'motif': 'document'}]}
    story = make_story('一份保单', captions, storyboard, 4.1)

    assert story['lines'][1]['start'] == 1.6
    assert story['lines'][1]['text'] == '然后核对合同。'
    assert story['lines'][1]['words'][0] == ['然', 1.6]
    assert story['lines'][1]['visual']['motif'] == 'document'
    assert story['end']['line'] == 3
    assert story['recap']['start'] > 4.1
    assert story['duration'] == pytest.approx(4.1 + runtime_module().OUTRO_TAIL_SECONDS)
    assert story['recap']['points'][0]['text'] in '先看保障。然后核对合同。'
    assert not story.get('draft')
    with pytest.raises(ValueError, match='字幕'):
        make_story('保险', [[1, 2, '合约'], [0, 1, '预算']], {}, 3)


def test_emphasis_only_marks_terms_spoken_in_each_caption():
    story = runtime_module().make_story('保险', [[0, 1, '看保险。'], [1, 2, '核对合同。'], [2, 3, '确认保险合同。']],
                                        {}, 3, emphasis='保险、合同、保费')

    assert [line['emphasis'] for line in story['lines']] == [['保险'], ['合同'], ['保险', '合同']]
    assert story['end']['emphasis'] == ['保险', '合同']


def test_runtime_with_missing_browser_cannot_report_ready(tmp_path, monkeypatch):
    monkeypatch.setenv('ACQUISITION_LANSHU_RUNTIME', str(tmp_path))
    (tmp_path / 'runtime.json').write_text(json.dumps({'browser': '/missing/chrome'}))
    assert runtime_module().runtime_ready() is False


def test_render_node_preserves_managed_macos_architecture():
    from pathlib import Path

    assert runtime_module().node_command(Path('/usr/local/bin/node'), 'arm64') == [
        '/usr/bin/arch', '-arm64', '/usr/local/bin/node',
    ]
    assert runtime_module().node_command(Path('/usr/local/bin/node'), None) == ['/usr/local/bin/node']


def test_make_story_never_splits_visual_beat_across_chapters():
    lanshu_runtime = runtime_module()
    make_story = lanshu_runtime.make_story
    # 38 lines mapped to 9 storyboard beats across 5 chapters (mirrors long-form casefile scripts)
    captions = [[round(i * 1.4, 3), round((i + 1) * 1.4, 3), f'第{i + 1}句文案内容说明。'] for i in range(38)]
    beat_ranges = [(0, 5), (6, 9), (10, 13), (14, 18), (19, 21), (22, 24), (25, 29), (30, 33), (34, 36)]
    beats = [
        {
            'start': captions[a][0],
            'end': captions[b][1],
            'layout': 'compare',
            'headline': f'分镜标题{idx + 1}',
            'subline': f'分镜要点{idx + 1}',
        }
        for idx, (a, b) in enumerate(beat_ranges)
    ]
    storyboard = {
        'source': 'ai_director',
        'chapters': [{'title': f'章节{k + 1}'} for k in range(5)],
        'beats': beats,
    }
    story = make_story('宝宝保险指南', captions, storyboard, captions[-1][1])
    assert len(story['chapters']) == 5
    # Verify every storyboard beat's lines belong to ONE single chapter (never split across chapters)
    chapters_by_headline: dict[str, set[str]] = {}
    for line in story['lines'][:-1]:  # exclude closing line
        hl = line['visual']['headline']
        chapters_by_headline.setdefault(hl, set()).add(line['chapter'])
    for hl, ch_set in chapters_by_headline.items():
        assert len(ch_set) == 1, f'Beat {hl} was split across chapters: {ch_set}'

    # Verify v11-casefile and performed_beats.js contain beat deduplication & non-overlapping tape guards
    casefile_html = (lanshu_runtime.SOURCES / 'kits' / 'v11-casefile' / 'index.html').read_text(encoding='utf-8')
    casefile_js = (lanshu_runtime.SOURCES / 'kits' / 'v11-casefile' / 'kit.js').read_text(encoding='utf-8')
    casefile_css = (lanshu_runtime.SOURCES / 'kits' / 'v11-casefile' / 'kit.css').read_text(encoding='utf-8')
    performed_js = (lanshu_runtime.SOURCES / 'performed_beats.js').read_text(encoding='utf-8')
    assert 'beatCardSlot' in casefile_html and 'beatGroupsOf' in casefile_html
    assert 'labelMaxW' in casefile_js and 'maxWidth' in casefile_js
    assert 'text-overflow: ellipsis' in casefile_css
    assert 'mergeConsecutiveBeats' in performed_js
