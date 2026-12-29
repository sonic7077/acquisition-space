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


def test_flat_v2_chinese_numerals_balanced_stages_and_zero_ellipsis_spam():
    """Regression test modeled on real 106s 60岁+ parents budget script."""
    paragraphs = [
        (0.0, 8.4, "爸妈过了六十岁 每人每年两千块买百万医疗险 够不够"),
        (8.4, 17.0, "按你准备的预算 爸妈各买一份 两份加起来一年最多四千块 摊到每个月 三百多块钱"),
        (17.0, 25.5, "这笔钱够不够 光看今年的报价还说不准 你得把今年 三年后 十年后的保费放在一起看"),
        (25.5, 35.2, "我做家庭风险与保障规划九年了 这一条不推产品 就跟你讲讲这笔预算怎么算"),
        (35.2, 45.2, "先看今年 按爸妈现在的身体情况 两个人能不能买 哪些病不在保障范围里"),
        (45.2, 53.0, "再要一份完整的费率表 找到爸爸和妈妈各自的年龄 看看今年每个人要交多少钱"),
        (53.0, 63.5, "接下来 把往后三年每个年龄对应的价格都看一遍 哪一年保费有变化 提前算出来"),
        (63.5, 72.5, "再看十年后 翻到合同里的续保条款 看看爸妈到那个年纪还能不能接着买 什么情况下调整保费"),
        (72.5, 80.5, "如果你手里有两份报价 先把年龄 保额 保障期限和交费方式对齐 再比保障"),
        (80.5, 92.5, "比如爸爸得了肺炎住院 医保报完以后 哪些能报 自付多少 院外药能不能报 都看合同"),
        (92.5, 102.5, "今天就拿张纸 爸妈名字分两行写 旁边留三栏 今年 三年后 十年后 对照一年四千块预算"),
        (102.5, 106.2, "我是张总 家庭风险保障独立顾问"),
    ]
    captions = [[a, b, t] for a, b, t in paragraphs]
    body = "\n".join(t for _, _, t in paragraphs)
    plan = flat_runtime.build_default_flat_plan(
        "爸妈过了60岁，保费怎么算",
        body,
        captions,
        106.2,
        owner_persona={"name": "张总", "role": "家庭风险保障独立顾问"},
    )
    shots = plan["shots"]
    acts = []
    for s in shots:
        if not acts or s["sceneAt"] != acts[-1]["sceneAt"]:
            acts.append(s)

    # Dynamic act count for 106s (>8, no old hard cap of 8) & balanced 5-stage rotation
    assert len(acts) >= 9
    assert set(a["stage"] for a in acts) == set(flat_runtime.VALID_STAGES)

    # Zero ellipsis truncation spam and zero duplicate money_table labels
    for a in acts:
        assert "…" not in a["pot"]
        assert "家庭风险保障" not in a["pot"]
        if a["stage"] == "money_table":
            piles = a["props"]["piles"]
            assert len(piles) == 3
            assert len({p["label"] for p in piles}) == 3
        for v in a["props"].values():
            if isinstance(v, str):
                assert "…" not in v

    # Chinese numeral conversion extracts Arabic forms cleanly
    nums = flat_runtime._extract_numeric_tokens("爸妈过了六十岁，每人每年两千块，两份一年四千块，摊到每月三百多块，再看三年后和十年后")
    assert "60岁" in nums
    assert "2000元" in nums
    assert "4000元" in nums


def test_flat_v2_compact_acts_sanitizer_and_safe_closeup_cameras():
    captions = [
        [0.0, 5.2, "爸妈过了六十岁，每人每年两千块买百万医疗险。"],
        [5.2, 11.0, "把今年、三年后、十年后的保费放在一起比一比。"],
        [11.0, 16.8, "重点核对续保条款和院外药报销范围。"],
    ]
    raw_acts_plan = {
        "title": "爸妈医疗险预算",
        "topic": "60岁医疗险预算",
        "acts": [
            {
                "from": 0.0,
                "to": 5.2,
                "stage": "service_window",
                "pot": "60岁以上",
                "punch": "预算够吗",
                "callout": "各买1份",
                "props": {"sign": "投保窗口", "screen_big": "60岁+", "banner": "每人每年2000元"},
            },
            {
                "from": 5.2,
                "to": 11.0,
                "stage": "money_table",
                "pot": "三时点比价",
                "punch": "别只看今年",
                "props": {
                    "table_title": "三个时点保费对照",
                    "piles": [
                        {"label": "今年", "amount": "看报价", "count": 1},
                        {"label": "3年后", "amount": "看费率", "count": 1},
                        {"label": "10年后", "amount": "看续保", "count": 1},
                    ],
                },
            },
            {
                "from": 11.0,
                "to": 16.8,
                "stage": "notice_board",
                "pot": "续保条款",
                "punch": "防踩坑",
                "props": {
                    "board_title": "重点核对清单",
                    "ok_title": "查续保条款",
                    "ok_sub": "确认能否续保",
                    "no_title": "只看首年价",
                    "no_sub": "忽略涨价风险",
                    "chips": ["续保资格", "调价条件", "院外药"],
                },
            },
        ],
    }
    plan = flat_runtime.sanitize_flat_plan(
        raw_acts_plan,
        title="爸妈医疗险预算",
        body=" ".join(c[2] for c in captions),
        captions=captions,
        duration=16.8,
        owner_persona={"name": "张总", "role": "保险顾问"},
    )
    assert plan["source"] == "ai_flat_storyboard"
    assert len(plan["shots"]) == 6  # 3 acts x (wide + safe closeup)
    # Safe closeup cameras stay within HUD/subtitle clearance coordinates
    sw_close = plan["shots"][1]
    assert sw_close["cam"] == {"cx": 810, "cy": 715, "k": 1.48}
    mt_wide, mt_close = plan["shots"][2], plan["shots"][3]
    assert mt_close["cam"] == {"cx": 1185, "cy": 640, "k": 1.38}
    # All-1 pile counts upgraded to distinct visual bundle heights [2, 3, 4]
    assert [p["count"] for p in mt_wide["props"]["piles"]] == [2, 3, 4]
    # notice_board wide huazi sits left of bulletin board (x < 600)
    nb_wide = plan["shots"][4]
    assert nb_wide["overlays"][0]["kind"] == "huazi"
    assert nb_wide["overlays"][0]["x"] < 550
