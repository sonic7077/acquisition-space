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


def test_jaycen_v5_all_variants_all_12_layouts_zero_fallback_and_2x_punch():
    """Verify all 3 pixel variants x all 12 layouts render cleanly with zero fallback (incl. arcade/warning stamp_mark)
    and that arcade triggers 2x punch_crop closeup on long beats."""
    from PIL import Image
    from scripts import pixel_video

    sample_beat = {
        "start": 0.0,
        "end": 6.5,
        "cue_at": 1.8,
        "headline": "结节投保核心核对",
        "label": "结节投保核对",
        "subline": "先看分级再核对条款免责",
        "stamp": "避坑",
        "callout": "千万别漏看除外责任条款",
        "text": "月缴十九块保额六百万，先看结节分级再对照条款免责。",
        "keywords": ["结节", "免责"],
        "compare": {
            "left_title": "盲目买低价",
            "left_body": "只看首月19块忽略续保条款",
            "right_title": "按分级核保",
            "right_body": "对照体检分级看清保证续保",
            "verdict": "条款比首月价更关键",
        },
        "bars": [
            {"label": "首月保费", "value": 19, "max": 120, "value_text": "19块", "tone": "default"},
            {"label": "全年保费", "value": 280, "max": 320, "value_text": "280元", "tone": "accent"},
            {"label": "五十岁后", "value": 1300, "max": 1500, "value_text": "1300元", "tone": "warn"},
        ],
        "metric": {"value": 19, "prefix": "", "unit": "块", "display": "19块", "caption": "首月吸引价"},
        "formula": {
            "parts": [
                {"text": "体检分级", "role": "term", "sub": "前提"},
                {"text": "+", "role": "op", "sub": ""},
                {"text": "条款免责", "role": "term", "sub": "核对"},
                {"text": "=", "role": "res", "sub": "稳妥投保"},
            ]
        },
        "steps": [
            {"num": 1, "title": "查报告", "detail": "翻出近两年超声与复查单", "at": 0.4},
            {"num": 2, "title": "核健告", "detail": "逐条如实对照健康告知", "at": 1.8},
            {"num": 3, "title": "看续保", "detail": "确认保证续保年限与除外", "at": 3.4},
        ],
        "receipt": {
            "header": "核对清单",
            "rows": [
                {"k": "结节分级", "v": "1-2级优先"},
                {"k": "保证续保", "v": "写进合同"},
                {"k": "院外特药", "v": "清单核对"},
            ],
            "total": "逐项核清再下单",
        },
        "flow": ["看体检分级", "查健康告知", "核免责续保"],
        "landmarks": ["体检整理", "智能核保", "稳妥承保"],
        "dialogue": [
            {"speaker": "client", "text": "查出结节还能买吗？"},
            {"speaker": "host", "text": "先看超声分级和条款"},
        ],
        "takeaways": ["先看结节分级", "核清保证续保", "别只盯首月价"],
    }

    layouts = (
        "hero", "compare", "bars", "number", "formula", "steps",
        "receipt", "warning", "chalk", "journey", "dialogue", "summary",
    )
    persona = {"name": "张总", "role": "家庭保障顾问"}

    for variant in ("arcade", "console", "quest"):
        for layout in layouts:
            bundle = jaycen_bridge.render_jaycen_frame(
                variant, layout, "city", 2.2, 0.0, 6.5, 1.8, sample_beat, (255, 190, 60),
                part=1, parts=6, title="查出结节还能买，月缴十九块", persona=persona,
            )
            assert bundle is not None, f"{variant}/{layout} unexpectedly fell back!"
            assert bundle["lo"].size == (480, 270)
            hi = bundle["lo"].resize((1920, 1080), Image.Resampling.NEAREST)
            jaycen_bridge.apply_jaycen_hi(hi, bundle, 2.2)

    # Verify arcade 2x punch_crop activates on long beats during closeup window and stays wide outside
    wide_b = jaycen_bridge.render_jaycen_frame(
        "arcade", "warning", "chasm", 1.0, 0.0, 6.5, 1.8, sample_beat, (255, 190, 60), part=1, parts=6,
    )
    punch_b = jaycen_bridge.render_jaycen_frame(
        "arcade", "warning", "chasm", 3.5, 0.0, 6.5, 1.8, sample_beat, (255, 190, 60), part=1, parts=6,
    )
    assert wide_b is not None and wide_b["punched"] is False
    assert punch_b is not None and punch_b["punched"] is True

    # Verify Jaycen v5 collapsing chapter chip collapses cleanly after 1.6s hold
    from pathlib import Path
    px = pixel_video.load_engine(Path(__file__).resolve().parents[2], aspect_ratio="16:9")
    chaps = [(0.0, "开场"), (6.0, "核心规则"), (12.0, "避坑总结")]
    bar_open = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    px.chapter_bar_v5(bar_open, 0.8, chaps, duration=18.0)
    bar_collapsed = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))
    px.chapter_bar_v5(bar_collapsed, 2.4, chaps, duration=18.0)
    # Full bar paints dark strip near left edge (x=80, y=24); collapsed chip leaves x=80, y=24 transparent!
    assert bar_open.getpixel((80, 24))[3] >= 180
    assert bar_collapsed.getpixel((80, 24))[3] == 0
    # Center chip (x=960, y=24) stays solid in collapsed state!
    assert bar_collapsed.getpixel((960, 24))[3] >= 180


def test_video_story_rejects_rhetorical_quantifiers_and_parses_cn_metrics():
    from scripts import video_story

    # Rhetorical small quantifiers must NOT trigger number kind or fake metric extraction
    for phrase in ("这一条专门给你讲清楚", "查出一次就别慌张", "今天记住两件事", "按以下三步核对条款"):
        kind, *_ = video_story.describe(phrase)
        assert kind != "number", f"Rhetorical phrase falsely classified as number: {phrase}"
        assert video_story._find_real_metrics(phrase) == [], f"Unexpected metric from: {phrase}"

    # Genuine Chinese & Arabic metrics must extract accurately
    m1 = video_story._find_real_metrics("查出结节还能买，一个月只要十九块，保额最高六百万")
    displays = [m["display"] for m in m1]
    assert "19块" in displays
    assert "600万" in displays
    m2 = video_story._find_real_metrics("过了五十岁，一年要交一千三百元，续保二十年")
    displays2 = [m["display"] for m in m2]
    assert "50岁" in displays2
    assert "1300元" in displays2
    assert "20年" in displays2


def test_jaycen_15_tone_sfx_track_audible_and_arcade_cuts_silent():
    import numpy as np

    beats = [
        {"start": 0.0, "end": 4.0, "cue_at": 1.2, "layout": "hero"},
        {"start": 4.0, "end": 10.0, "cue_at": 5.5, "layout": "warning"},
        {"start": 10.0, "end": 15.0, "cue_at": 11.5, "layout": "number"},
    ]
    cuts = [4.0, 10.0]
    arc_sfx = jaycen_bridge.build_jaycen_sfx_track(beats, 15.0, variant="arcade", cuts=cuts)
    qst_sfx = jaycen_bridge.build_jaycen_sfx_track(beats, 15.0, variant="quest", cuts=cuts)
    assert float(np.max(np.abs(arc_sfx))) >= 0.25
    assert float(np.max(np.abs(qst_sfx))) >= 0.25
    # Verify arcade has zero cut-whoosh right before cut at 4.0s (window 3.92..4.02s)
    i0, i1 = int(3.92 * 44100), int(4.02 * 44100)
    arc_cut_rms = float(np.sqrt(np.mean(arc_sfx[i0:i1] ** 2)))
    qst_cut_rms = float(np.sqrt(np.mean(qst_sfx[i0:i1] ** 2)))
    assert arc_cut_rms < 0.002, f"Expected silent arcade cut, got rms={arc_cut_rms:.4f}"
    assert qst_cut_rms > 0.005, f"Expected subtle quest cut whoosh, got rms={qst_cut_rms:.4f}"


def test_jaycen_v5_preflight_eliminates_80s_ppt_and_rotates_skins():
    """Verify preflight_pixel_storyboard splits an 80s 8-claim PPT monolith into dense <=8.5s acting beats,
    rotates stage skins with zero consecutive repeats, caps narrative chapter_idx to 1..5, and fixes truncation."""
    captions = []
    t = 0.0
    captions.append([0.0, 5.5, "孩子确诊重疾到底能赔多少？拿大黄蜂18号全能版算一笔账。"])
    t = 5.5
    captions.append([5.5, 11.5, "本次测算投保单：0岁宝宝、50万保额、终身保障、30年交。"])
    t = 11.5
    claims = [
        "第一笔首次重疾赔付50万元，按基本保额百分之百给付。",
        "第二笔少儿特疾额外赔付65万元，确诊白血病直接触发。",
        "第三笔重疾增长金按保单年度累计，最高达到108%。",
        "第四笔疾病关爱金核验是否在30岁前首次确诊触发。",
        "第五笔恶性肿瘤重度拓展金，前提是之前确诊过原位癌。",
        "第六笔白血病骨髓移植给付50万，定向覆盖移植治疗。",
        "第七笔特疾移植医疗津贴按合同约定定额发放。",
        "第八笔恶性肿瘤津贴持续治疗分三年赔付。",
    ]
    for c in claims:
        # Each claim spans ~10s (2 caption rows of 5s each -> 80s total!)
        captions.append([round(t, 2), round(t + 4.8, 2), c])
        captions.append([round(t + 4.8, 2), round(t + 9.6, 2), f"这部分按合同条款逐项核对金额和触发条件。"])
        t += 9.6
    captions.append([round(t, 2), round(t + 8.0, 2), "第五层定额给付与报销分开算，大黄蜂18号3311.5元，青云卫7号4575元。"])
    t += 8.0
    captions.append([round(t, 2), round(t + 5.0, 2), "以上内容只是责任简述，最终给付以合同为准。"])
    t += 5.0
    captions.append([round(t, 2), round(t + 4.0, 2), "我是张总，保险经纪人。"])
    total_dur = round(t + 4.0, 2)

    # Deliberately simulate the old 12-beat PPT monolith (including an 80s single 'steps' beat!)
    ppt_storyboard = {
        "title": "孩子确诊重疾能赔多少",
        "duration": total_dur,
        "source": "ai_storyboard",
        "chapters": [
            {"n": 1, "title": "理赔算账", "start": 0.0},
            {"n": 2, "title": "八笔责任", "start": 11.5},
            {"n": 3, "title": "同口径比价", "start": 88.3},
            {"n": 4, "title": "回看合同", "start": 96.3},
        ],
        "beats": [
            {"start": 0.0, "end": 11.5, "layout": "hero", "stage_skin": "night_street", "headline": "孩子确诊重疾能赔多少", "text": captions[0][2]},
            {
                "start": 11.5, "end": 88.3, "layout": "steps", "stage_skin": "desk",
                "headline": "八笔赔付逐项开账", "text": " ".join(claims),
                "steps": [
                    {"num": i + 1, "title": f"第{i + 1}笔", "detail": c[:20], "at": 11.5 + i * 9.6}
                    for i, c in enumerate(claims)
                ],
            },
            {"start": 88.3, "end": 96.3, "layout": "compare", "stage_skin": "desk", "headline": "定额给付与报销分开算", "text": captions[-3][2]},
            {"start": 96.3, "end": 101.3, "layout": "warning", "stage_skin": "desk", "headline": "最终给付以合同为准", "text": captions[-2][2]},
            {"start": 101.3, "end": total_dur, "layout": "summary", "stage_skin": "night_street", "headline": "我是张总", "text": captions[-1][2]},
        ],
    }

    upgraded = jaycen_bridge.preflight_pixel_storyboard(
        ppt_storyboard, captions, total_dur, variant="quest", title="孩子确诊重疾能赔多少",
    )
    beats = upgraded["beats"]
    pf = upgraded["preflight"]
    assert pf["passed"] is True
    assert pf["splits_applied"] >= 8
    assert len(beats) >= 14, f"Expected dense >=14 beats for {total_dur}s, got {len(beats)}"
    assert pf["avg_shot_seconds"] <= 8.0
    assert pf["max_shot_seconds"] <= 11.5
    assert pf["distinct_skin_count"] >= 4

    # Zero consecutive identical stage_skin across the entire video
    for i in range(1, len(beats)):
        assert beats[i]["stage_skin"] != beats[i - 1]["stage_skin"], f"Consecutive skin repeat at beat {i}: {beats[i]['stage_skin']}"
    # Every beat carries narrative chapter_idx in 1..5 and acting directives
    for b in beats:
        assert 1 <= int(b["chapter_idx"]) <= 5
        assert b.get("action") and b.get("actor_mood")

    # Semantic cleaner must NEVER break numbers or leave awkward dangling truncation
    assert jaycen_bridge._compact_value_text("3311.5元", 8) == "3311.5元"
    assert not jaycen_bridge._clean("孩子确诊重疾到底能赔多少？拿大黄蜂18号全能版", 18).endswith("1")
    assert not jaycen_bridge._clean("698%只在白血病触发", 7).endswith("在白")


def test_jaycen_v5_all_variants_punch_opaque_namecard_and_strict_no_downgrade(monkeypatch, tmp_path):
    """Verify 2x punch_crop across all 3 variants, opaque obsidian gold namecard on kraft paper,
    non-occluding outro plaque above hero/blob faces, and strict RuntimeError if jaycen_ready() is False."""
    import numpy as np
    import pytest
    from PIL import Image
    from scripts import pixel_video

    beat = {
        "start": 0.0, "end": 6.5, "cue_at": 1.6, "chapter_idx": 2,
        "stage_skin": "paper_kraft", "second_beat": "核清条款",
        "headline": "三款重疾保费对比", "subline": "同口径测算保费差距",
        "text": "大黄蜂18号3311.5元，大黄蜂17号4165元，青云卫7号4575元。",
        "bars": [
            {"label": "大黄蜂18号", "value": 3311.5, "max": 5000, "value_text": "3311.5元", "tone": "ok"},
            {"label": "大黄蜂17号", "value": 4165, "max": 5000, "value_text": "4165元", "tone": "default"},
            {"label": "青云卫7号", "value": 4575, "max": 5000, "value_text": "4575元", "tone": "warn"},
        ],
    }
    persona = {"name": "张伟", "industry": "保险经纪人", "role": "保险经纪人"}

    # All 3 variants must activate 2x punch_crop closeup on long beats (>= 5.0s)
    for var in ("arcade", "quest", "console"):
        b_wide = jaycen_bridge.render_jaycen_frame(var, "bars", "study", 1.0, 0.0, 6.5, 1.6, beat, (255, 190, 60), part=2, parts=20, persona=persona)
        b_close = jaycen_bridge.render_jaycen_frame(var, "bars", "study", 3.6, 0.0, 6.5, 1.6, beat, (255, 190, 60), part=2, parts=20, persona=persona)
        assert b_wide is not None and b_wide["punched"] is False
        assert b_close is not None and b_close["punched"] is True

    # On bright paper_kraft background, top-left gold namecard upper half must remain opaque dark obsidian (no washout!)
    from pathlib import Path
    px = pixel_video.load_engine(Path(__file__).resolve().parents[2], aspect_ratio="16:9")
    b_kraft = jaycen_bridge.render_jaycen_frame("quest", "bars", "study", 1.2, 0.0, 6.5, 1.6, beat, (255, 190, 60), part=2, parts=20, persona=persona)
    hi = b_kraft["lo"].resize((1920, 1080), Image.Resampling.NEAREST)
    jaycen_bridge.apply_jaycen_hi(hi, b_kraft, 1.2)
    pixel_video._draw_gold_namecard(px, hi, persona, 1.2)
    # Sample upper obsidian strip inside namecard (between medallion and right border, strictly inside x1)
    card_x1 = pixel_video._draw_gold_namecard(px, hi, persona, 1.2)
    upper_strip = np.asarray(hi.crop((112, 78, min(card_x1 - 24, 240), 102)).convert("RGB"), dtype=np.float32)
    assert float(upper_strip.mean()) < 90.0, f"Namecard top half washed out on bright kraft paper! mean={upper_strip.mean():.1f}"

    # Outro plaque sits cleanly in upper sky (y=164..432), leaving seated protagonist/blob area (y=560..720) unobstructed!
    b_outro = jaycen_bridge.render_jaycen_frame(
        "quest", "summary", "street", 5.2, 3.0, 6.5, 4.0,
        {"start": 3.0, "end": 6.5, "headline": "总结", "text": "我是张伟，保险经纪人。"},
        (255, 190, 60), part=19, parts=20, persona=persona, outro_line="我是张伟，保险经纪人。",
    )
    hi_outro = b_outro["lo"].resize((1920, 1080), Image.Resampling.NEAREST)
    before_faces = np.asarray(hi_outro.crop((320, 520, 1620, 740)).convert("RGB"), dtype=np.float32)
    jaycen_bridge.apply_jaycen_hi(hi_outro, b_outro, 5.2)
    after_faces = np.asarray(hi_outro.crop((320, 520, 1620, 740)).convert("RGB"), dtype=np.float32)
    assert float(np.mean(np.abs(after_faces - before_faces))) < 0.5, "Outro plaque occluded seated protagonist/blob faces!"

    # Strict anti-downgrade: 16:9 pixel render MUST fail fast if jaycen_ready() is False (zero silent PPT fallback!)
    monkeypatch.setattr(pixel_video, "jaycen_ready", lambda: False)
    manifest = tmp_path / "job.json"
    manifest.write_text('{"title":"测试","body":"测试正文","variant":"quest","aspect_ratio":"16:9"}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="严禁降级"):
        pixel_video.render(manifest, Path(__file__).resolve().parents[2])


def test_jaycen_v5_polish_theme_props_no_arcade_night_street_metrics_and_no_truncation():
    """Verify all 5 polish refinements from video_(19).mp4 audit:
    1) Non-medical topics (pension/finance) do NOT use medical red-cross / clinic windows; medical topics DO.
    2) arcade & console NEVER receive night_street (empty chairs shell); quest still uses it.
    3) steps reveals step #1 immediately on beat start (zero blank-desk frame) and keeps 5-6 char titles intact.
    4) _find_real_metrics / _extract_metric parses '两三百元' & prioritizes money over '1年'; _short_stamp keeps '限条件'.
    5) warning callout (28 chars) & formula sub (10 chars) render cleanly without cutting last character."""
    from scripts import video_story

    # 1) Topic detection & themed windows/badges
    pension_beat = {
        "start": 0.0, "end": 6.0, "cue_at": 1.6, "motif": "money", "stage_skin": "night_street",
        "headline": "缴费档次拉大后差距明显", "subline": "基础养老金加个人账户",
        "text": "如果每年缴费只有两三百元，年限达标不代表月领高。",
        "flow": ["缴费档次低", "个人账户少", "月领金额低"],
        "steps": [
            {"num": 1, "title": "查缴费年限", "detail": "先查已经累计缴了多少年", "at": 0.9},
            {"num": 2, "title": "看账户余额", "detail": "核对个人账户实际余额", "at": 2.4},
            {"num": 3, "title": "问可补年份", "detail": "确认当地允许补缴的年份", "at": 4.0},
        ],
    }
    medical_beat = {
        "start": 0.0, "end": 6.0, "cue_at": 1.6, "motif": "health",
        "headline": "住院报销先看医保", "text": "父母生病住院要先用医保报销再用百万医疗险。",
    }
    assert jaycen_bridge._is_medical_topic(pension_beat, "城乡居民养老保险补缴怎么算") is False
    assert jaycen_bridge._is_medical_topic(medical_beat, "爸妈住院医疗险") is True

    # 2) preflight_pixel_storyboard bans night_street for arcade & console, preserves for quest
    raw_sb = {
        "title": "城乡居民养老保险补缴怎么算",
        "duration": 18.0,
        "beats": [
            {"start": 0.0, "end": 6.0, "layout": "hero", "stage_skin": "night_street", "headline": "居民养老补缴", "text": "城乡居民养老保险补缴怎么算"},
            {"start": 6.0, "end": 12.0, "layout": "steps", "stage_skin": "night_street", "headline": "先查这三件事", "steps": pension_beat["steps"], "text": "查缴费年限 看账户余额 问可补年份"},
            {"start": 12.0, "end": 18.0, "layout": "summary", "stage_skin": "night_street", "headline": "我是张总", "text": "我是张总 保险经纪人"},
        ],
    }
    caps = [[0.0, 6.0, raw_sb["beats"][0]["text"]], [6.0, 12.0, raw_sb["beats"][1]["text"]], [12.0, 18.0, raw_sb["beats"][2]["text"]]]
    arc_pf = jaycen_bridge.preflight_pixel_storyboard(raw_sb, caps, 18.0, variant="arcade", title=raw_sb["title"])
    con_pf = jaycen_bridge.preflight_pixel_storyboard(raw_sb, caps, 18.0, variant="console", title=raw_sb["title"])
    qst_pf = jaycen_bridge.preflight_pixel_storyboard(raw_sb, caps, 18.0, variant="quest", title=raw_sb["title"])
    assert all(b["stage_skin"] != "night_street" for b in arc_pf["beats"])
    assert all(b["stage_skin"] != "night_street" for b in con_pf["beats"])
    assert any(b["stage_skin"] == "night_street" for b in qst_pf["beats"])

    # 3) steps reveals step #1 right at t = start + 0.05 (even when steps[0]["at"] = 0.9!) & keeps full 5-char title
    st_bundle = jaycen_bridge.render_jaycen_frame(
        "arcade", "steps", "study", 0.05, 0.0, 6.0, 1.8, pension_beat, (255, 190, 60),
        part=1, parts=6, title="城乡居民养老保险补缴怎么算",
    )
    assert st_bundle is not None
    rendered_step_texts = [t_item[2] for t_item in st_bundle["hk_texts"]]
    assert any("查缴费年限" in txt for txt in rendered_step_texts), f"5-char step title truncated or missing at t=0.05: {rendered_step_texts}"

    # 4) Approximate Chinese money metric extraction & priority over '1年' + 3-char stamp preservation
    ms = video_story._find_real_metrics("一年是两三百元，年限达标不代表月领高")
    assert any(m["display"] == "两三百元" for m in ms), ms
    best_m = video_story._extract_metric("一年是两三百元，年限达标不代表月领高", "", "按最低档缴费")
    assert best_m["display"] == "两三百元", best_m
    assert jaycen_bridge._short_stamp("限条件") == "限条件"
    assert jaycen_bridge._short_stamp("防断缴") == "防断缴"
    assert jaycen_bridge._rolling_metric_text(250, "两三百元", "元", 0.4) == "两三百元"

    # 5) warning callout & formula sub preserve full copy without clipping last character
    warn_beat = {
        "start": 0.0, "end": 5.5, "cue_at": 1.4, "stamp": "限条件", "motif": "document",
        "headline": "补缴政策有严格条件限制", "callout": "别把一次性补齐当成通用办法",
        "text": "别把一次性补齐当成通用办法，各地政策有条件限制。",
    }
    w_bundle = jaycen_bridge.render_jaycen_frame(
        "arcade", "warning", "city", 2.0, 0.0, 5.5, 1.4, warn_beat, (255, 190, 60),
        part=2, parts=6, title="城乡居民养老保险补缴怎么算",
    )
    w_texts = "".join(t_item[2] for t_item in w_bundle["hk_texts"])
    assert "通用办法" in w_texts, w_texts
    assert "限条件" in w_texts, w_texts

    form_beat = {
        "start": 0.0, "end": 5.5, "cue_at": 1.4, "motif": "money",
        "headline": "养老金怎么算出来", "subline": "基础养老金加个人账户除以139",
        "formula": {
            "parts": [
                {"text": "基础养老金", "role": "term", "sub": "当地统一标准"},
                {"text": "+", "role": "op", "sub": ""},
                {"text": "个人账户", "role": "term", "sub": "月领待遇还包含"},
                {"text": "=", "role": "op", "sub": ""},
                {"text": "月领金额", "role": "res", "sub": "终身领取"},
            ]
        },
    }
    f_bundle = jaycen_bridge.render_jaycen_frame(
        "arcade", "formula", "study", 2.0, 0.0, 5.5, 1.4, form_beat, (255, 190, 60),
        part=3, parts=6, title="城乡居民养老保险补缴怎么算",
    )
    f_texts = "".join(t_item[2] for t_item in f_bundle["hk_texts"])
    assert "月领待遇还包含" in f_texts, f_texts


def test_jaycen_v5_full_upstream_assets_preflight_qa_and_catalog_copy(tmp_path):
    """Verify full official Jaycen v5 vendored files, official preflight & QA gates, and v5 catalog copy."""
    import wave
    import numpy as np
    from pathlib import Path
    from PIL import Image
    from scripts import style_demos

    up = Path(__file__).resolve().parents[2] / "scripts" / "jaycen_upstream"
    for rel in (
        "film_kit.py", "hongguo_kit.py", "scene_kit.py", "character_kit.py",
        "chart_kit.py", "motion_kit.py", "audio_kit.py",
        "preflight.py", "qa_check.py", "cover_kit.py", "caption_kit.py",
        "align_cues.py", "build_narration.py", "regress_check.py",
        "references/style-spec.md", "references/hongguo-acting.md", "references/pipeline.md",
        "examples/ep01_film.py", "templates/episode/film.py",
    ):
        assert (up / rel).is_file(), f"Missing official Jaycen v5 file: {rel}"
    assert jaycen_bridge.jaycen_ready() is True

    # PIXEL_STYLES descriptions must reflect Jaycen v5 (no stale v3 copy)
    for var, (name, desc) in video_schemes.PIXEL_STYLES.items():
        assert "Jaycen v5" in desc, f"{var} ({name}) stale description: {desc}"
        assert "v3" not in desc.lower(), f"{var} still mentions v3: {desc}"
    assert style_demos.PIXEL_DEMO_VERSION == "v8-jaycen-v5-full-20261231"

    # Official preflight PASS with 4-tuple (start, end, low, high) scenes
    beats = [
        {"start": 0.0, "end": 3.0, "stage_skin": "desk", "layout": "hero"},
        {"start": 3.0, "end": 6.0, "stage_skin": "study", "layout": "bars"},
    ]
    cuts = [3.0]
    chapters = [(0.0, "开场"), (3.0, "数据拆解")]
    timed_subs = [(0.1, 2.9, [("核心规则先看清", None)]), (3.1, 5.9, [("柱状图对比保费", None)])]

    def _moving_low(t: float):
        v = int((t * 40) % 200) + 20
        return Image.new("RGB", (480, 270), (v, (v + 60) % 255, 120))

    scenes_4 = [(0.0, 3.0, _moving_low, lambda c, t: None), (3.0, 6.0, _moving_low, lambda c, t: None)]
    pf_ok = jaycen_bridge.run_official_jaycen_preflight(
        beats, cuts, chapters, timed_subs, 6.0, variant="arcade", scenes=scenes_4,
    )
    assert pf_ok["official_preflight"] is True
    assert pf_ok["verdict"] == "PASS", pf_ok
    assert pf_ok["errors"] == []
    assert pf_ok["static_shots"] == []

    # Official preflight FAIL on broken cuts / empty beats / crashing scene
    pf_bad = jaycen_bridge.run_official_jaycen_preflight(
        beats, [5.0, 2.0], chapters, timed_subs, 6.0, variant="arcade", sample_motion=False,
    )
    assert pf_bad["verdict"] == "FAIL"
    assert len(pf_bad["errors"]) >= 2

    def _broken_low(t: float):
        raise ValueError("boom")

    pf_crash = jaycen_bridge.run_official_jaycen_preflight(
        beats, cuts, chapters, timed_subs, 6.0, variant="console",
        scenes=[(0.0, 3.0, _broken_low, None), (3.0, 6.0, _moving_low, None)],
    )
    assert pf_crash["verdict"] == "FAIL"
    assert any("渲染报错" in e for e in pf_crash["errors"])

    # Official QA check catches missing video + fallback fatal gate + voice-subtitle alignment + Zpix glyphs
    wav_path = tmp_path / "narration.wav"
    sr = 16000
    pcm = np.zeros(sr * 6, dtype=np.int16)
    # Put voice activity right at 0.1s..2.5s and 3.1s..5.5s
    t_seg = np.linspace(0.0, 2.4, int(sr * 2.4), endpoint=False)
    tone = (np.sin(2.0 * np.pi * 240.0 * t_seg) * 12000).astype(np.int16)
    pcm[int(0.1 * sr):int(0.1 * sr) + len(tone)] = tone
    pcm[int(3.1 * sr):int(3.1 * sr) + len(tone)] = tone
    with wave.open(str(wav_path), "wb") as wf:
        wf.setparams((1, 2, sr, 0, "NONE", "not compressed"))
        wf.writeframes(pcm.tobytes())

    qa_missing = jaycen_bridge.run_jaycen_qa_check(
        tmp_path / "does_not_exist.mp4", 6.0, jaycen_stats={"jaycen": 100, "fallback": 2},
    )
    assert qa_missing["official_qa"] is True
    assert qa_missing["ok"] is False
    assert any("降级帧" in e for e in qa_missing["fatal_errors"])
    assert any("不存在" in e for e in qa_missing["fatal_errors"])

    # Fake existing file to exercise Zpix glyph & VAD alignment without requiring a full encode
    dummy_mp4 = tmp_path / "dummy.mp4"
    dummy_mp4.write_bytes(b"")
    qa_vad = jaycen_bridge.run_jaycen_qa_check(
        dummy_mp4, 6.0,
        jaycen_stats={"jaycen": 180, "fallback": 0},
        timed_subs=timed_subs,
        chapters=chapters,
        persona={"name": "张伟", "role": "保险顾问"},
        voice_path=wav_path,
    )
    assert qa_vad["zpix_missing_glyphs"] == []
    assert qa_vad["voice_subtitle_max_offset_s"] is not None
    assert qa_vad["voice_subtitle_max_offset_s"] <= 0.15
    assert qa_vad["fatal_errors"] == []
