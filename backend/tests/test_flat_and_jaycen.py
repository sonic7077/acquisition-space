"""Unit tests for Jaycen v5 pixel upgrade and Flat Vector (stagekit-texture) explainer integration."""
from __future__ import annotations

from scripts import flat_runtime, jaycen_bridge, video_schemes
from backend.app.integrations.video_covers import VIDEO_STYLE_COVER_ART_DIRECTION


def test_catalog_includes_flat_vector_and_locks_16_9():
    schemes = video_schemes.catalog(framevideo_available=True)
    by_id = {s["id"]: s for s in schemes}
    assert set(by_id.keys()) == {"pixel", "lanshu", "markmap", "flat", "framevideo"}
    assert by_id["flat"]["variants"][0]["id"] == "vector"
    assert by_id["flat"]["variants"][0]["name"] == "平涂矢量"
    for sid, sc in by_id.items():
        assert sc["aspect"] == "16:9", sid
        assert sc["supported_aspects"] == ["16:9"], sid
        assert sc["default_aspect"] == "16:9", sid
    assert ("flat", "vector") in VIDEO_STYLE_COVER_ART_DIRECTION


def test_jaycen_v5_bridge_and_sanitized_namecard():
    assert jaycen_bridge.jaycen_ready() is True
    mods = jaycen_bridge._load_modules()
    nc = mods["FK"].DEFAULT_NAMECARD
    assert nc.name1 == "" and nc.org == "" and nc.lic == ""
    beat = {"headline": "医保先打底", "subline": "大额医疗兜底", "text": "先买医保再配百万医疗"}
    for variant in ("arcade", "console", "quest"):
        img = jaycen_bridge.render_jaycen_scene_lo(
            variant, "hero", "city", 1.2, 0.0, 3.0, 0.8, beat, (255, 190, 60), part=0, parts=3
        )
        assert img is not None and img.size == (480, 270)


def test_flat_plan_builder_and_sanitizer_dynamic_badge():
    captions = [
        [0.0, 3.2, "一次性补缴九万块钱，先去窗口问清基础规则。"],
        [3.2, 6.5, "九万除以一百三十九，每月大约六百四十七元。"],
        [6.5, 10.0, "按年缴费有补贴，补缴往年没有补贴，别踩坑。"],
        [10.0, 14.0, "最后记住三步核对，以当地经办口径和条款为准。"],
    ]
    plan = flat_runtime.build_default_flat_plan(
        "一次性补缴划算吗",
        " ".join(c[2] for c in captions),
        captions,
        14.0,
        owner_persona={"name": "张伟", "role": "保险顾问"},
    )
    assert plan["badge"] == {"name": "张伟", "role": "保险顾问"}
    assert plan["shots"][0]["from"] == 0.0
    assert plan["shots"][-1]["to"] == 14.0
    for i in range(1, len(plan["shots"])):
        assert abs(plan["shots"][i]["from"] - plan["shots"][i - 1]["to"]) < 1e-3
    assert all(s["stage"] in flat_runtime.VALID_STAGES for s in plan["shots"])

    # Without persona, badge must be None (zero hardcoded third-party name)
    plan_no_owner = flat_runtime.build_default_flat_plan("测试", "内容", captions, 14.0, owner_persona=None)
    assert plan_no_owner["badge"] is None

    # Sanitizer repairs invalid stage/camera and continuous timestamps
    repaired = flat_runtime.sanitize_flat_plan(
        {
            "title": "测试标题",
            "shots": [
                {"stage": "invalid_stage", "from": 0, "to": 5, "cam": {"cx": 0, "cy": 0, "k": 5.0}, "pot": "重点1"},
                {"stage": "night_desk", "from": 4, "to": 10, "trans": "unknown", "pot": "重点2"},
            ],
        },
        title="测试标题",
        body="正文",
        captions=captions,
        duration=14.0,
    )
    assert repaired["shots"][0]["stage"] in flat_runtime.VALID_STAGES
    assert repaired["shots"][0]["cam"]["k"] <= 2.0
    assert repaired["shots"][-1]["to"] == 14.0
    assert repaired["source"] == "ai_flat_storyboard"
