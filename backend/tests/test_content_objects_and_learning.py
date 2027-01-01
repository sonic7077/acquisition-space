"""Unit & real-render tests for copy-drawn `object_scene` and per-requester learning across Pixel & Lanshu."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.db import Record, database  # noqa: E402
from backend.app.video_director import direct_storyboard  # noqa: E402
from backend.app.video_learning import (  # noqa: E402
    count_reused_in_storyboard,
    extract_storyboard_lesson,
    recall_storyboard_lessons,
)
from scripts.content_objects import (  # noqa: E402
    render_pixel_object_sprite,
    validate_and_sync_beat_objects,
)
from scripts.jaycen_bridge import (  # noqa: E402
    apply_jaycen_hi,
    build_jaycen_sfx_track,
    jaycen_ready,
    preflight_pixel_storyboard,
    render_jaycen_frame,
)
from scripts.lanshu_runtime import make_story  # noqa: E402


# Novel non-insurance "绿萝黄叶" objects drawn strictly with canonical 6-token bounded paths
_POTHOS_POT_OBJ = {
    'label': '绿萝盆栽',
    'anchor': '绿萝黄叶',
    'motion': 'rise',
    'layers': [
        ['coral', 'M28 62 L72 62 L66 90 L34 90 Z'],
        ['teal', 'M50 62 Q34 44 26 28 Q42 36 50 52 Z'],
        ['gold', 'M50 62 Q68 46 78 30 Q62 40 50 52 Z'],
    ],
    'parts': [
        {
            'layers': [3],
            'pivot': [50, 62],
            'track': [[0, 0, 0, 0], [1000, 0, 4, 14], [2000, 0, 0, -6]],
        },
    ],
}

_WATERING_CAN_OBJ = {
    'label': '过量浇水',
    'anchor': '浇水太勤',
    'motion': 'swing',
    'layers': [
        ['sky', 'M24 44 L66 44 L66 78 L24 78 Z'],
        ['teal', 'M66 56 L86 38 L90 42 L66 64 Z'],
        ['white', 'M24 50 Q12 58 24 70'],
    ],
    'parts': [
        {
            'layers': [1, 2],
            'pivot': [50, 60],
            'track': [[0, 0, 0, 0], [1200, 2, -2, 22], [2400, 0, 0, 0]],
        },
    ],
    'link_to': 1,
}

_SUNLIGHT_OBJ = {
    'label': '散射窗光',
    'anchor': '散射光',
    'motion': 'pulse',
    'layers': [
        ['gold', 'M36 32 L64 32 L64 60 L36 60 Z'],
        ['sky', 'M18 72 L82 72 L76 84 L24 84 Z'],
    ],
    'track': [[0, 0, 0, 0], [1200, 0, -4, 6]],
}


def test_validate_and_sync_beat_objects_aligns_anchors_and_fits_tracks():
    captions = [
        {'start': 4.0, 'end': 7.5, 'text': '很多人养绿萝黄叶，其实是浇水太勤闷坏了根。'},
        {'start': 7.5, 'end': 10.5, 'text': '换到阳台散射光位置，一周浇一次就能缓过来。'},
    ]
    raw = [dict(_POTHOS_POT_OBJ), dict(_WATERING_CAN_OBJ), dict(_SUNLIGHT_OBJ)]
    out = validate_and_sync_beat_objects(raw, captions, 4.0, 10.5, min_items=2, max_items=3)

    assert len(out) == 3
    assert out[0]['at'] < out[1]['at'] < out[2]['at']
    assert 0.0 <= out[0]['at'] < 3.5
    assert out[2]['at'] >= 3.5  # '散射光' is spoken in second caption (>= 7.5s -> at >= 3.5s)
    assert out[1]['link_to'] == 1
    assert out[0]['parts'][0]['layers'] == [3]

    # Auto-fit valid <=4000ms track cleanly into shorter remaining beat ms
    long_sun = {
        **_SUNLIGHT_OBJ,
        'track': [[0, 0, 0, 0], [3800, 0, -4, 6]],
    }
    fitted = validate_and_sync_beat_objects(
        [dict(_POTHOS_POT_OBJ), long_sun], captions, 4.0, 9.0, min_items=2, max_items=3,
    )
    rem_ms = round((9.0 - (4.0 + fitted[1]['at'])) * 1000)
    assert fitted[1]['track'][-1][0] <= rem_ms


def test_validate_and_sync_beat_objects_rejects_bad_paths_colors_and_anchors():
    captions = [{'start': 0.0, 'end': 6.0, 'text': '先看绿萝黄叶，再排查浇水太勤。'}]

    # Out-of-bounds coordinate (>100)
    bad_coord = {**_POTHOS_POT_OBJ, 'layers': [['teal', 'M0 0 L150 50 Z'], ['gold', 'M10 10 L30 30 Z']]}
    with pytest.raises(ValueError, match='0至100'):
        validate_and_sync_beat_objects([bad_coord, dict(_WATERING_CAN_OBJ)], captions, 0.0, 6.0)

    # Disallowed color token
    bad_color = {**_POTHOS_POT_OBJ, 'layers': [['purple', 'M10 10 L40 40 Z'], ['gold', 'M20 20 L50 50 Z']]}
    with pytest.raises(ValueError, match='色名'):
        validate_and_sync_beat_objects([bad_color, dict(_WATERING_CAN_OBJ)], captions, 0.0, 6.0)

    # Anchors out of spoken order
    no_link_can = {k: v for k, v in _WATERING_CAN_OBJ.items() if k != 'link_to'}
    with pytest.raises(ValueError, match='按顺序'):
        validate_and_sync_beat_objects([no_link_can, dict(_POTHOS_POT_OBJ)], captions, 0.0, 6.0)

    # Self-link rejected
    bad_link = {**_WATERING_CAN_OBJ, 'link_to': 2}
    with pytest.raises(ValueError, match='另一物件'):
        validate_and_sync_beat_objects([dict(_POTHOS_POT_OBJ), bad_link], captions, 0.0, 6.0)


@pytest.mark.parametrize('variant', ['arcade', 'console', 'quest'])
def test_jaycen_pixel_object_scene_renders_all_three_variants_and_sfx(variant):
    if not jaycen_ready():
        pytest.skip('Jaycen kit not available')

    captions = [
        [0.0, 3.6, '很多人养绿萝黄叶，其实是浇水太勤闷坏了根。'],
        [3.6, 7.2, '换到阳台散射光位置，一周浇一次就能缓过来。'],
    ]
    objs = validate_and_sync_beat_objects(
        [dict(_POTHOS_POT_OBJ), dict(_WATERING_CAN_OBJ), dict(_SUNLIGHT_OBJ)],
        captions, 0.0, 7.2, min_items=2, max_items=3,
    )
    beat = {
        'start': 0.0,
        'end': 7.2,
        'layout': 'object_scene',
        'headline': '绿萝黄叶根因演示',
        'subline': '控水配散射光',
        'keywords': ['绿萝黄叶', '浇水太勤'],
        'cue': '绿萝黄叶',
        'cue_at': 1.2,
        'stage_skin': 'trading' if variant == 'console' else ('paper_cream' if variant == 'quest' else 'hongguo_night'),
        'action': 'present_object',
        'actor_mood': 'point',
        'objects': objs,
        'text': '很多人养绿萝黄叶，其实是浇水太勤闷坏了根。换到阳台散射光位置，一周浇一次就能缓过来。',
    }

    # Direct sprite rasterizer changes cleanly with articulated parts over time
    sp_a = render_pixel_object_sprite(objs[0], 72, 0.0, variant=variant)
    sp_b = render_pixel_object_sprite(objs[0], 72, 1.0, variant=variant)
    assert sp_a.size == (72, 72) and sp_a.mode == 'RGBA'
    assert np.count_nonzero(np.array(sp_a)[:, :, 3]) > 200
    assert not np.array_equal(np.array(sp_a), np.array(sp_b))

    # Full 480x270 + 1920x1080 render across early, wide (all 3 objects), and 2x punch-in closeup
    f1 = render_jaycen_frame(variant, 'object_scene', 'study', 1.4, 0.0, 7.2, 1.2, beat, (240, 190, 60))
    f_wide = render_jaycen_frame(variant, 'object_scene', 'study', 6.8, 0.0, 7.2, 1.2, beat, (240, 190, 60))
    f_punch = render_jaycen_frame(variant, 'object_scene', 'study', 5.4, 0.0, 7.2, 1.2, beat, (240, 190, 60))
    assert f1 is not None and f_wide is not None and f_punch is not None
    assert f1['lo'].size == (480, 270) and f_wide['lo'].size == (480, 270)
    assert not np.array_equal(np.array(f1['lo']), np.array(f_wide['lo']))
    wide_labels = [row[2] for row in f_wide['hk_texts']]
    assert all(lbl in wide_labels for lbl in ('绿萝盆栽', '过量浇水', '散射窗光'))
    assert f_punch['punched'] is True
    assert any(row[2] == '散射窗光' for row in f_punch['hk_texts'])

    # Composite crisp 1080p overlay cleanly
    canvas = f_wide['lo'].resize((1920, 1080), Image.Resampling.NEAREST)
    apply_jaycen_hi(canvas, f_wide, 6.8)
    assert canvas.size == (1920, 1080)

    # Preflight preserves object_scene intact without splitting it
    pf = preflight_pixel_storyboard({'beats': [beat], 'duration': 7.2}, captions, 7.2, variant=variant, title='绿萝黄叶')
    assert len(pf['beats']) == 1
    assert pf['beats'][0]['layout'] == 'object_scene'
    assert len(pf['beats'][0]['objects']) == 3

    # Action-synced 8-bit SFX track has non-silent hits for object arrivals
    sfx = build_jaycen_sfx_track([beat], 7.2, variant=variant)
    assert float(np.max(np.abs(sfx))) > 0.05


@pytest.mark.parametrize('scheme,variant', [('pixel', 'arcade'), ('lanshu', 'editorial')])
def test_direct_storyboard_requires_object_scene_on_full_script_and_learns_per_requester(monkeypatch, tmp_path, scheme, variant):
    engine, Session = database(tmp_path / f'{scheme}.db')
    app = SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path, Session=Session))
    monkeypatch.setattr('backend.app.video_director.llm_director_ready', lambda _app: True)

    captions = [
        [0.0, 5.0, '家里养的绿萝总黄叶，很多人以为是缺水，其实刚好相反。'],
        [5.0, 12.0, '先看绿萝黄叶的样子，大多是浇水太勤把根闷坏了，得移到散射光位置。'],
        [12.0, 20.0, '每天少浇一半水，剪掉发黑的烂根，通风晾干表层土。'],
        [20.0, 28.0, '按这两步做完，两周后新芽就会重新冒出来。'],
    ]
    body = ''.join(c[2] for c in captions)

    # 1) A >24s plan with ZERO object_scene beats must be rejected on first attempt and retried
    no_obj_plan = {
        'brief': {'question': '绿萝黄叶怎么办', 'point': '控水通风加散射光', 'thread': '查黄叶再控水通风'},
        'chapters': [{'title': '排查黄叶', 'start': 0.0}, {'title': '恢复生机', 'start': 12.0}],
        'beats': [
            {
                'start': 0.0, 'end': 5.0, 'layout': 'hero', 'headline': '绿萝黄叶别瞎浇水',
                'subline': '多半不是缺水', 'keywords': ['绿萝', '黄叶'], 'cue': '黄叶',
                'text': captions[0][2], 'stage_skin': 'hongguo_night', 'action': 'wave', 'actor_mood': 'wave',
            },
            {
                'start': 5.0, 'end': 12.0, 'layout': 'chalk', 'headline': '浇水太勤易闷根',
                'subline': '挪到散射光处', 'keywords': ['浇水太勤', '散射光'], 'cue': '浇水太勤',
                'flow': ['观察黄叶', '停止勤浇', '移至散射光'],
                'text': captions[1][2], 'stage_skin': 'interior', 'action': 'flip_card', 'actor_mood': 'nod',
            },
            {
                'start': 12.0, 'end': 20.0, 'layout': 'steps', 'headline': '修根通风两步法',
                'subline': '剪烂根晾表土', 'keywords': ['烂根', '通风'], 'cue': '烂根',
                'steps': [{'num': 1, 'title': '剪烂根', 'detail': '剪掉发黑的烂根'}, {'num': 2, 'title': '晾表土', 'detail': '通风晾干表层土'}],
                'text': captions[2][2], 'stage_skin': 'desk', 'action': 'open_vault', 'actor_mood': 'point',
            },
            {
                'start': 20.0, 'end': 28.0, 'layout': 'summary', 'headline': '两周冒出健康新芽',
                'subline': '控水加通风', 'keywords': ['新芽'], 'cue': '新芽',
                'takeaways': ['先查烂根', '减少浇水', '保证散射光'],
                'text': captions[3][2], 'stage_skin': 'city', 'action': 'seal_policy', 'actor_mood': 'wave',
            },
        ],
    }

    with_obj_plan = json.loads(json.dumps(no_obj_plan, ensure_ascii=False))
    with_obj_plan['beats'][1] = {
        'start': 5.0, 'end': 12.0, 'layout': 'object_scene',
        'headline': '绿萝黄叶根因演示', 'subline': '浇水太勤闷根',
        'keywords': ['绿萝黄叶', '浇水太勤', '散射光'], 'cue': '绿萝黄叶',
        'text': captions[1][2], 'stage_skin': 'interior', 'action': 'present_object', 'actor_mood': 'point',
        'objects': [dict(_POTHOS_POT_OBJ), dict(_WATERING_CAN_OBJ), dict(_SUNLIGHT_OBJ)],
    }

    seen_payloads: list[dict] = []
    responses = [json.dumps(no_obj_plan, ensure_ascii=False), json.dumps(with_obj_plan, ensure_ascii=False)]

    def fake_llm(_app, *, system_prompt, user_payload, **_kwargs):
        seen_payloads.append(json.loads(user_payload))
        return responses.pop(0)

    monkeypatch.setattr('backend.app.video_director._call_director_llm', fake_llm)

    try:
        sb1 = direct_storyboard(
            app, title='绿萝黄叶怎么救', body=body, captions=captions,
            scheme=scheme, variant=variant, audio_duration=28.0,
            requester='test_learner_alice', draft_id='draft_plant_1',
        )
        assert len(seen_payloads) == 2  # First rejected (no object_scene), second succeeded!
        assert any(b['layout'] == 'object_scene' for b in sb1['beats'])
        assert sb1['learning_stats']['references'] == 0

        # 2) Extract lesson & persist an attached record for test_learner_alice
        lesson = extract_storyboard_lesson(sb1, scheme)
        assert lesson is not None
        assert len(lesson['components']) == 3
        assert len(lesson['tracks']) == 1

        rec_id = f'test-{scheme}-lesson-job-1'
        with Session() as db:
            db.add(Record(
                id=rec_id,
                kind='pixel_media_jobs',
                payload={
                    'id': rec_id,
                    'status': 'attached',
                    'scheme': scheme,
                    'requested_by': 'test_learner_alice',
                    'draft_id': 'draft_plant_1',
                    'deleted_at': None,
                    'storyboard_lesson': lesson,
                },
            ))
            db.commit()

            # Verify strict per-requester and per-scheme isolation
            recalled_alice = recall_storyboard_lessons(db, 'test_learner_alice', 'draft_plant_2', scheme, sb1['direction_rules'])
            recalled_bob = recall_storyboard_lessons(db, 'test_learner_bob', 'draft_plant_2', scheme, sb1['direction_rules'])
            recalled_other_scheme = recall_storyboard_lessons(
                db, 'test_learner_alice', 'draft_plant_2', 'lanshu' if scheme == 'pixel' else 'pixel', sb1['direction_rules'],
            )
            assert len(recalled_alice) == 1
            assert len(recalled_bob) == 0
            assert len(recalled_other_scheme) == 0

        # 3) Direct a SECOND video for test_learner_alice -> recalls component_library & counts reuse!
        seen_payloads.clear()
        responses.append(json.dumps(with_obj_plan, ensure_ascii=False))
        sb2 = direct_storyboard(
            app, title='发财树黄叶怎么救', body=body, captions=captions,
            scheme=scheme, variant=variant, audio_duration=28.0,
            requester='test_learner_alice', draft_id='draft_plant_2',
        )
        assert len(seen_payloads) == 1
        assert len(seen_payloads[0]['component_library']) >= 1
        assert len(seen_payloads[0]['motion_library']) >= 1
        assert sb2['learning_stats']['references'] == 1
        assert sb2['learning_stats']['reused'] >= 1
        assert count_reused_in_storyboard(sb2, seen_payloads[0]['motion_library'], seen_payloads[0]['component_library']) >= 1
    finally:
        engine.dispose()


def test_lanshu_story_preserves_object_scene_beats_for_performed_beats_js():
    captions = [
        [0.0, 4.0, '绿萝黄叶多半是浇水太勤，先摆到散射光位置。'],
        [4.0, 8.0, '按这个方法调整两周就能重新发新芽。'],
    ]
    objs = validate_and_sync_beat_objects(
        [dict(_POTHOS_POT_OBJ), dict(_WATERING_CAN_OBJ), dict(_SUNLIGHT_OBJ)],
        captions[:1], 0.0, 4.0,
    )
    sb = {
        'beats': [
            {'start': 0.0, 'end': 4.0, 'layout': 'object_scene', 'headline': '绿萝黄叶排查', 'objects': objs},
            {'start': 4.0, 'end': 8.0, 'layout': 'summary', 'headline': '两周恢复新芽', 'takeaways': ['控水', '散射光']},
        ],
    }
    story = make_story('绿萝黄叶', captions, sb, 8.0)
    assert story['lines'][0]['visual']['layout'] == 'object_scene'
    assert len(story['lines'][0]['visual']['objects']) == 3
    assert story['lines'][0]['visual']['objects'][0]['label'] == '绿萝盆栽'


def test_boundary_split_punctuation_contraction_and_reorder_anchor_sync():
    # 1) Exact regression: overlapping caption [50.8, 54.6] contains '检查费' before beat_start=52.4
    boundary_caps = [
        {'start': 50.8, 'end': 54.6, 'text': '看门诊、检查费、化验费这些日常花销，'},
        {'start': 54.6, 'end': 57.13, 'text': '普通家庭自己都能扛得住。'},
    ]
    obj1 = {**_POTHOS_POT_OBJ, 'label': '检查开销', 'anchor': '检查费'}
    obj2 = {**_WATERING_CAN_OBJ, 'label': '家庭兜底', 'anchor': '扛得住', 'link_to': 1}
    synced = validate_and_sync_beat_objects([obj1, obj2], boundary_caps, 52.4, 57.13)
    assert len(synced) == 2
    assert synced[0]['at'] == 0.0
    assert 0.0 < synced[1]['at'] < (57.13 - 52.4)

    # 2) Punctuation & natural Chinese contraction ('检查的费用' -> anchor '检查费')
    contracted_caps = [
        {'start': 0.0, 'end': 3.5, 'text': '住院前做检查、化验的费用，'},
        {'start': 3.5, 'end': 7.0, 'text': '超过免赔额的部分才按比例报。'},
    ]
    c_obj1 = {**_POTHOS_POT_OBJ, 'label': '检查费用', 'anchor': '检查费'}
    c_obj2 = {**_SUNLIGHT_OBJ, 'label': '免赔门槛', 'anchor': '免赔额'}
    c_synced = validate_and_sync_beat_objects([c_obj1, c_obj2], contracted_caps, 0.0, 7.0)
    assert 0.0 <= c_synced[0]['at'] < c_synced[1]['at'] < 7.0

    # 3) allow_reorder=True sorts reversed anchors by spoken timestamp & remaps link_to cleanly
    reordered = validate_and_sync_beat_objects(
        [
            {**_WATERING_CAN_OBJ, 'label': '过量浇水', 'anchor': '浇水太勤', 'link_to': 2},
            {**_POTHOS_POT_OBJ, 'label': '绿萝盆栽', 'anchor': '绿萝黄叶'},
        ],
        [{'start': 0.0, 'end': 6.0, 'text': '先看绿萝黄叶，再排查浇水太勤。'}],
        0.0,
        6.0,
        allow_reorder=True,
    )
    assert [it['label'] for it in reordered] == ['绿萝盆栽', '过量浇水']
    assert reordered[0]['at'] < reordered[1]['at']
    assert reordered[1]['link_to'] == 1


def test_direct_storyboard_retry_includes_speech_and_gracefully_paces_paraphrased_anchor(monkeypatch):
    app = SimpleNamespace(state=SimpleNamespace())
    monkeypatch.setattr('backend.app.video_director.llm_director_ready', lambda _app: True)
    captions = [
        [0.0, 5.0, '少儿医疗险怎么选，咱们分五档慢慢看。'],
        [5.0, 11.0, '日常发烧拍片和抽血化验这类花销，普通家庭自己就能扛。'],
    ]
    body = ''.join(c[2] for c in captions)
    # Anchor '检查费' is a conceptual paraphrase of '拍片和抽血化验' (zero 2-char overlap)
    paraphrase_plan = {
        'brief': {'question': '少儿医疗险分几档', 'point': '先保大病再补小额', 'thread': '分档对比医疗开销'},
        'chapters': [{'title': '分档看保障', 'start': 0.0}],
        'beats': [
            {
                'start': 0.0, 'end': 5.0, 'layout': 'hero', 'headline': '少儿医疗分五档',
                'subline': '按花销大小配齐', 'keywords': ['少儿医疗险', '五档'], 'cue': '五档',
                'text': captions[0][2], 'stage_skin': 'hongguo_night', 'action': 'wave', 'actor_mood': 'wave',
            },
            {
                'start': 5.0, 'end': 11.0, 'layout': 'object_scene', 'headline': '小额花销自己扛',
                'subline': '重点留给大病', 'keywords': ['抽血化验', '普通家庭'], 'cue': '抽血化验',
                'text': captions[1][2], 'stage_skin': 'desk', 'action': 'present_object', 'actor_mood': 'point',
                'objects': [
                    {**_POTHOS_POT_OBJ, 'label': '检查费单', 'anchor': '检查费'},
                    {**_SUNLIGHT_OBJ, 'label': '家庭兜底', 'anchor': '普通家庭'},
                ],
            },
        ],
    }
    prompts_seen: list[str] = []

    def fake_llm(_app, *, system_prompt, **_kwargs):
        prompts_seen.append(system_prompt)
        return json.dumps(paraphrase_plan, ensure_ascii=False)

    monkeypatch.setattr('backend.app.video_director._call_director_llm', fake_llm)
    result = direct_storyboard(
        app, title='少儿医疗险怎么选', body=body, captions=captions,
        scheme='pixel', variant='arcade', audio_duration=11.0,
    )
    # Attempt 0 rejected and gave retry prompt the ACTUAL spoken text of the beat;
    # Attempt 1 gracefully paced the remaining paraphrased anchor instead of crashing the whole video!
    assert len(prompts_seen) == 2
    assert '该时段实际口播' in prompts_seen[1]
    assert '拍片和抽血化验' in prompts_seen[1]
    obj_beat = result['beats'][1]
    assert obj_beat['layout'] == 'object_scene'
    assert len(obj_beat['objects']) == 2
    assert 0.0 <= obj_beat['objects'][0]['at'] < obj_beat['objects'][1]['at'] < 6.0

