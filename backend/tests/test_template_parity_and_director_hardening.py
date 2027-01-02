"""Regression tests for:
1. Windows Errno 22 media_cache filename sanitization + timeline_bundle__ dual-prefix compatibility.
2. AI Director 4-layer hardening (L1 sanitize_motion_track/sanitize_component, L2 single-beat chart degrade, L4 caption window splitting & runtime_policy).
3. Unified Media Studio 17 video + 4 card effect template 1-to-1 parity & input_schema contracts.
4. Queue stale/zombie auto-closure & pixel_media ready/attached status mapping.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from executor.vcat_agent import VcatAgentRunner
from scripts.content_objects import validate_and_sync_beat_objects
from scripts.flat_runtime import (
    check_component,
    check_motion_track,
    sanitize_component,
    sanitize_motion_track,
)
from backend.app.video_director import (
    _degrade_beat_to_text_layout,
    _split_captions_into_windows,
)
from backend.app.local_workshop.tool_landscape import DEFAULT_RUNTIME_POLICY, _normalize_runtime_policy_fields
from backend.app.local_workshop.presenter_pipeline import build_presenter_dispatch_payload


# ---------------------------------------------------------------------------
# 1. Windows Errno 22 cross-platform media_cache filename safety
# ---------------------------------------------------------------------------

def test_safe_cache_stem_strips_windows_illegal_chars_and_bounds_length():
    bad_id = 'timeline_bundle:348d16b9ade2429c8b8032:timeline-bundle.tar.gz'
    stem = VcatAgentRunner._safe_cache_stem(bad_id)
    for ch in '<>:"/\\|?*':
        assert ch not in stem
    assert len(stem) <= 72
    assert "timeline_bundle" in stem

    very_long = "timeline_bundle:" + ("a" * 160) + ":narration.mp3"
    long_stem = VcatAgentRunner._safe_cache_stem(very_long)
    assert ":" not in long_stem
    assert len(long_stem) <= 72


def test_presenter_pipeline_emits_windows_safe_timeline_bundle_asset_ids(tmp_path: Path):
    work = tmp_path / "pm-win-01"
    work.mkdir()
    (work / "narration.mp3").write_bytes(b"fake-mp3")
    (work / "explainer-source.mp4").write_bytes(b"fake-mp4")

    plan, refs = build_presenter_dispatch_payload(
        data_dir=tmp_path,
        job_id="ws-win-01",
        pm_id="pm-win-01",
        work_dir=work,
        title="Windows 兼容测试",
        body="家庭医疗险三条底线：保证续保、外购药、健康告知。",
        has_explainer_transition=True,
    )
    assert plan["packaging_mode"] == "enhanced"
    assert len(refs) == 3
    for ref in refs:
        aid = str(ref["asset_id"])
        assert aid.startswith("timeline_bundle__pm-win-01__")
        assert ":" not in aid


# ---------------------------------------------------------------------------
# 2. AI Director L1 deterministic lossless sanitization (replaying exact prod bugs)
# ---------------------------------------------------------------------------

def test_sanitize_motion_track_fixes_prod_pixel_error_cases():
    # Exact failure patterns observed in prod: floats, missing [0,0,0,0], dx=22>15, rot=48>35, <100ms gap, >6 frames
    dirty_track = [
        [0.0, 2.4, -1.0, 0.0],
        [50, 22, -19, 48],
        [80, 10, 5, -42],
        [200, 12, 4, 15],
        [500, -18, 16, -20],
        [1200, 8, 2, 10],
        [2400, 0, 0, 0],
    ]
    cleaned = sanitize_motion_track(dirty_track)
    assert check_motion_track(cleaned) == cleaned
    assert cleaned[0] == [0, 0, 0, 0]
    assert 2 <= len(cleaned) <= 6
    assert all(all(type(v) is int for v in frame) for frame in cleaned)
    assert all(abs(f[1]) <= 15 and abs(f[2]) <= 15 and abs(f[3]) <= 35 for f in cleaned)


def test_sanitize_component_fixes_prod_lanshu_parts_track_and_count_cases():
    # Exact failure observed in prod Lanshu run: both `parts` and `track` present + 5 parts + overlapping layers + float pivot
    dirty_comp = {
        "layers": [
            ["ink", "M 10 10 L 90 10 L 90 90 L 10 90 Z"],
            ["teal", "M 20 20 L 80 20 L 80 80 L 20 80 Z"],
            ["gold", "M 30 30 L 70 30 L 70 70 L 30 70 Z"],
            ["coral", "M 35 35 L 65 35 L 65 65 L 35 65 Z"],
            ["sky", "M 40 40 L 60 40 L 60 60 L 40 60 Z"],
            ["white", "M 45 45 L 55 45 L 55 55 L 45 55 Z"],
        ],
        "track": [[0, 0, 0, 0], [500, 5, 0, 0]],  # mutually exclusive with parts!
        "parts": [
            {"layers": [1, 2], "pivot": [50.4, 120], "track": [[0, 0, 0, 0], [400, 20, 0, 40]]},
            {"layers": [3], "pivot": [50, 50], "track": [[100, 5, 0, 0]]},
            {"layers": [4], "pivot": [-5, 50], "track": [[0, 0, 0, 0], [50, 0, 0, 0]]},
            {"layers": [5], "pivot": [50, 50], "track": [[0, 0, 0, 0], [500, 0, -8, 12]]},
            {"layers": [6], "pivot": [50, 50], "track": [[0, 0, 0, 0], [600, 4, 4, 0]]},
        ],
    }
    cleaned = sanitize_component(dirty_comp)
    assert "track" not in cleaned
    assert len(cleaned["parts"]) == 4
    checked = check_component(cleaned)
    assert len(checked["parts"]) == 4


def test_validate_and_sync_beat_objects_succeeds_after_lossless_sanitization():
    captions = [
        {"start": 0.0, "end": 4.0, "text": "先看保证续保年限，再看外购药责任。"},
    ]
    raw_objects = [
        {
            "label": "保证续保合同",
            "anchor": "保证续保",
            "motion": "invalid_motion",
            "layers": [
                ["ink", "M 10 10 L 80 10 L 80 90 L 10 90 Z"],
                ["teal", "M 20 30 L 70 30 L 70 50 L 20 50 Z"],
            ],
            "track": [[0, 0, 0, 0], [40, 25, -20, 50]],
            "parts": [{"layers": [2], "pivot": [50, 50], "track": [[0, 0, 0, 0], [300, 18, 0, 0]]}],
            "link_to": 2,
        },
        {
            "label": "院外特药清单",
            "anchor": "外购药",
            "motion": "pulse",
            "layers": [
                ["gold", "M 15 15 L 85 15 L 85 85 L 15 85 Z"],
                ["coral", "M 30 30 L 70 30 L 70 70 L 30 70 Z"],
            ],
            "track": [[0, 2, 0, 0], [500, 16, 0, 45]],
        },
    ]
    synced = validate_and_sync_beat_objects(raw_objects, captions, 0.0, 4.0, min_items=2, max_items=3)
    assert len(synced) == 2
    assert synced[0]["motion"] == "rise"
    assert synced[0]["link_to"] == 2
    assert "track" not in synced[0]  # kept finer `parts`


# ---------------------------------------------------------------------------
# 3. AI Director L2 single-beat metric degrade & L4 segmented windowing + runtime_policy
# ---------------------------------------------------------------------------

def test_degrade_beat_to_text_layout_clears_hallucinated_chart_fields():
    from scripts.video_story import VALID_LAYOUTS

    beat = {
        "start": 4.0,
        "end": 9.0,
        "layout": "bars",
        "text": "单件佣金可能就几十到几百",
        "bars": [{"label": "医疗险", "value": 500, "value_text": "500元"}],
    }
    _degrade_beat_to_text_layout(beat, beat["text"], "图表数值与当前口播不符")
    assert beat["layout"] == "chalk"
    assert beat["layout"] in VALID_LAYOUTS
    assert "bars" not in beat
    assert beat["headline"]
    assert isinstance(beat.get("flow"), list) and len(beat["flow"]) >= 2


def test_pixel_director_survives_l2_chart_degrade_and_preflight_step_split(monkeypatch):
    """Regression for 图5: L2 degrade + preflight_pixel_storyboard splitting >3 steps must NOT trigger 编译后镜头与导演方案不符."""
    import json as _json
    from backend.app import video_director as vd

    caps = [
        [0.0, 4.0, "六百块和上万块，保障差在哪？"],
        [4.0, 8.0, "第一看住院医疗，第二看外购药，第三看重疾，第四看续保。"],
        [8.0, 12.0, "先看核心保费区别，别被宣传误导。"],
    ]
    calls = []

    def fake_llm(*_a, **_kw):
        calls.append(1)
        return _json.dumps({
            "brief": {"question": "六百块和上万块差在哪", "point": "按核心责任分层对比", "thread": "医疗与重疾保单"},
            "beats": [
                {
                    "start": 0.0, "end": 4.0, "layout": "hero",
                    "text": "六百块和上万块，保障差在哪？", "headline": "六百与上万差别",
                    "stage_skin": "desk", "action": "flip_card", "actor_mood": "point",
                },
                {
                    "start": 4.0, "end": 8.0, "layout": "steps",
                    "text": "第一看住院医疗，第二看外购药，第三看重疾，第四看续保。",
                    "headline": "四项核心排查",
                    "steps": [
                        {"num": 1, "title": "第1步", "detail": "看住院医疗"},
                        {"num": 2, "title": "第2步", "detail": "看外购药"},
                        {"num": 3, "title": "第3步", "detail": "看重疾责任"},
                        {"num": 4, "title": "第4步", "detail": "看续保条款"},
                    ],
                    "stage_skin": "board", "action": "point_card", "actor_mood": "talk",
                },
                {
                    "start": 8.0, "end": 12.0, "layout": "bars",
                    "text": "先看核心保费区别，别被宣传误导。", "headline": "保费拆解",
                    "bars": [
                        {"label": "方案A", "value": 9999, "value_text": "9999元"},
                        {"label": "方案B", "value": 8888, "value_text": "8888元"},
                    ],
                    "stage_skin": "arcade_hud", "action": "hold_sign", "actor_mood": "warn",
                },
            ],
        }, ensure_ascii=False)

    monkeypatch.setattr(vd, "llm_director_ready", lambda _: True)
    monkeypatch.setattr(vd, "_call_director_llm", fake_llm)
    sb = vd.direct_storyboard(
        object(),
        title="六百块和上万块，保障差在哪",
        body="六百块和上万块，保障差在哪？第一看住院医疗，第二看外购药，第三看重疾，第四看续保。先看核心保费区别，别被宣传误导。",
        captions=caps,
        scheme="pixel",
        variant="arcade",
        audio_duration=12.0,
    )
    assert len(calls) == 2  # retried once on ungrounded bars, then L2 cleanly degraded only beat 3 to chalk
    assert sb["sanitized_metric_beats"] == 1
    assert len(sb["beats"]) >= 3  # preflight_pixel_storyboard split the 4-step beat cleanly without failing!
    assert sb["beats"][-1]["layout"] == "chalk"


def test_extract_draft_hashtags_merges_tags_and_publish_copy():
    from backend.app.writing import extract_draft_hashtags

    payload = {
        "tags": ["父母保险", "#意外险"],
        "publish_copy": "爸妈摔一跤该翻哪张保单？#父母保险该怎么买 #百万医疗 #意外险 #123",
    }
    assert extract_draft_hashtags(payload) == ["父母保险", "意外险", "父母保险该怎么买", "百万医疗"]


def test_split_captions_into_windows_and_runtime_policy_defaults():
    # 140s script with 28 captions -> splits into 3 balanced contiguous windows
    caps = [[i * 5.0, (i + 1) * 5.0, f"第{i + 1}句测试口播内容。"] for i in range(28)]
    windows = _split_captions_into_windows(caps, max_windows=3, target_window_sec=48.0)
    assert len(windows) == 3
    flattened = [c for w in windows for c in w]
    assert flattened == caps

    norm = _normalize_runtime_policy_fields({"segmented_director_enabled": True, "segmented_director_max_workers": 99})
    assert DEFAULT_RUNTIME_POLICY["segmented_director_enabled"] is True
    assert norm["segmented_director_max_workers"] == 5
    assert norm["segmented_director_threshold_sec"] == 60


# ---------------------------------------------------------------------------
# 4. 1-to-1 Legacy Template Expansion (17 Video + 4 Card) & Input Schema
# ---------------------------------------------------------------------------

def test_unified_templates_expand_1_to_1_with_legacy_schemes(tmp_path: Path, monkeypatch):
    from backend.app.local_workshop import media_tree
    from scripts.video_schemes import LANSHU_STYLES, PIXEL_STYLES

    fake_studio = [
        {"id": "copy-pixel-explainer", "name": "像素风", "compiler_kind": "pixel_jaycen", "tags": {"output_modalities": ["video"]}},
        {"id": "copy-lanshu-explainer", "name": "蓝书", "compiler_kind": "timeline_lanshu", "tags": {"output_modalities": ["video"]}},
        {"id": "copy-framevideo-compositor", "name": "数字人", "compiler_kind": "framevideo_polish", "tags": {"output_modalities": ["video"]}},
        {"id": "copy-guizang-social-card", "name": "归藏", "compiler_kind": "guizang_html_card", "tags": {"output_modalities": ["image"]}},
    ]
    monkeypatch.setattr(media_tree, "list_studio_skills", lambda db, only_published=True: fake_studio)
    monkeypatch.setattr(media_tree, "ensure_default_demos", lambda *a, **kw: {})
    monkeypatch.setattr(media_tree, "list_visible_customer_skills", lambda *a, **kw: [])

    fake_app = SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path))
    fake_user = SimpleNamespace(id="u-test", role="user")

    video_tpls = media_tree._list_unified_templates(fake_app, None, fake_user, "video")
    pixel_ids = [t["id"] for t in video_tpls if t.get("template_group") == "像素风"]
    lanshu_ids = [t["id"] for t in video_tpls if t.get("template_group") == "信息图"]
    assert len(pixel_ids) == len(PIXEL_STYLES) == 3
    assert len(lanshu_ids) == len(LANSHU_STYLES) == 10
    # 3 pixel + 10 lanshu + 1 flat + 1 markmap + 1 framevideo + 1 ffmpeg_local = 17 video templates
    assert len(video_tpls) == 17
    # Verify input_schema contracts
    fv_tpl = next(t for t in video_tpls if t["base_skill_id"] == "copy-framevideo-compositor")
    assert fv_tpl["input_schema"]["requires_audio"] is True
    assert fv_tpl["input_schema"]["allow_custom_audio"] is False
    assert fv_tpl["input_schema"]["digital_human_mode"] == "presenter"

    px_tpl = next(t for t in video_tpls if t["id"] == "copy-pixel-explainer:arcade")
    assert px_tpl["name"] == "像素风 · 街机闯关"
    assert px_tpl["input_schema"]["supported_aspects"] == ["16:9"]
    assert px_tpl["input_schema"]["allow_custom_audio"] is True

    # Strict Server-mode group ordering: 像素风(3) -> 信息图(10) -> 思维导图(1) -> 平涂矢量(1) -> 数字人口播(1) -> 本机快速合片(1)
    ordered_groups = []
    for t in video_tpls:
        g = t.get("template_group")
        if not ordered_groups or ordered_groups[-1] != g:
            ordered_groups.append(g)
    assert ordered_groups == ["像素风", "信息图", "思维导图", "平涂矢量", "数字人口播", "本机快速合片"]

    # Every Server-engine video template MUST attach its real Server MP4 demo URL, top-level cover AND cached poster_url
    for t in video_tpls:
        eng = t.get("engine_scheme")
        if eng in ("pixel", "lanshu", "markmap", "flat"):
            dd = t.get("default_demo") or {}
            cov = dd.get("cover") or {}
            assert cov.get("modality") == "image"
            assert str(cov.get("asset_url") or "").startswith(f"/api/assets/pixel/demos/{eng}/{t['default_variant']}/poster")
            outs = dd.get("outputs") or []
            assert outs and outs[0]["modality"] == "video"
            assert outs[0]["asset_url"].startswith(f"/api/assets/pixel/demos/{eng}/{t['default_variant']}")
            assert outs[0]["poster_url"].startswith(f"/api/assets/pixel/demos/{eng}/{t['default_variant']}/poster")

    card_tpls = media_tree._list_unified_templates(fake_app, None, fake_user, "card")
    card_groups = {t.get("template_group") for t in card_tpls}
    assert {"杂志留白", "商务网格", "朋友圈", "公众号"}.issubset(card_groups)


def test_builtin_official_video_baselines_work_without_db_publish(tmp_path: Path, monkeypatch):
    """Even when Skill Studio DB has ZERO lab_published rows, all 17 video templates appear in exact Server order."""
    from backend.app.local_workshop import media_tree
    from backend.app.local_workshop.studio import get_official_baseline_studio_skill

    monkeypatch.setattr(media_tree, "list_studio_skills", lambda db, only_published=True: [])
    monkeypatch.setattr(media_tree, "ensure_default_demos", lambda *a, **kw: {})
    monkeypatch.setattr(media_tree, "list_visible_customer_skills", lambda *a, **kw: [])

    fake_app = SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path))
    fake_user = SimpleNamespace(id="u-test", role="user")
    video_tpls = media_tree._list_unified_templates(fake_app, None, fake_user, "video")
    assert len(video_tpls) == 17
    assert video_tpls[0]["id"] == "copy-pixel-explainer:arcade"
    assert video_tpls[3]["id"].endswith(":editorial")
    assert video_tpls[13]["template_group"] == "思维导图"
    assert video_tpls[14]["template_group"] == "平涂矢量"
    assert video_tpls[15]["id"] == "copy-framevideo-compositor"
    assert video_tpls[16]["id"] == "workshop-media-video-local"

    # Official baseline skills resolve cleanly without DB rows
    assert get_official_baseline_studio_skill("copy-pixel-explainer") is not None
    assert get_official_baseline_studio_skill("copy-framevideo-compositor") is not None

    # Descriptive root node display meta replaces generic "首次生成极轻小样"
    tpl_lbl, voice_lbl = media_tree._resolve_root_node_display_meta(
        "video", "copy-lanshu-explainer", "蓝书", {"variant": "chalkboard", "voice": "chanjing_female"}
    )
    assert tpl_lbl == "信息图 · 黑板报"
    assert voice_lbl == "蝉镜音频"


def test_style_demo_poster_extraction_and_disk_cache(tmp_path: Path):
    """ensure_style_demo_poster extracts a <=480px JPEG from MP4 and reuses cache until MP4 mtime advances."""
    import os
    import time
    import av
    import numpy as np
    from PIL import Image
    from scripts.style_demos import ensure_style_demo_poster

    demo_dir = tmp_path / "video-style-demos" / "pixel"
    demo_dir.mkdir(parents=True)
    mp4_path = demo_dir / "arcade.mp4"

    # Generate a tiny 640x360 1s solid-color MP4 via PyAV
    with av.open(str(mp4_path), mode="w") as container:
        stream = container.add_stream("libx264", rate=10)
        stream.width = 640
        stream.height = 360
        stream.pix_fmt = "yuv420p"
        arr = np.zeros((360, 640, 3), dtype=np.uint8)
        arr[:, :, 0] = 32
        arr[:, :, 1] = 128
        arr[:, :, 2] = 220
        for _ in range(10):
            frame = av.VideoFrame.from_ndarray(arr, format="rgb24")
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)

    poster1 = ensure_style_demo_poster(tmp_path, "pixel", "arcade", mp4_path=mp4_path)
    assert poster1 is not None and poster1.is_file()
    with Image.open(poster1) as img:
        assert img.format == "JPEG"
        assert img.width == 480
        assert img.height == 270
    mtime1 = poster1.stat().st_mtime

    # Second call hits disk cache without rewriting
    poster2 = ensure_style_demo_poster(tmp_path, "pixel", "arcade", mp4_path=mp4_path)
    assert poster2 == poster1
    assert poster2.stat().st_mtime == mtime1

    # Advancing MP4 mtime invalidates and refreshes poster
    future_ts = time.time() + 10
    os.utime(mp4_path, (future_ts, future_ts))
    poster3 = ensure_style_demo_poster(tmp_path, "pixel", "arcade", mp4_path=mp4_path)
    assert poster3 is not None and poster3.stat().st_mtime != mtime1


def test_ai_refine_interpreter_and_flat_brand_palette_injection(tmp_path: Path):
    """Natural-language color comment ('我希望页面已红色为主。') parses cleanly and injects real brand_palette into flat plan."""
    import json
    import tarfile
    import wave
    from backend.app.local_workshop.media_tree import _ai_interpret_refine_feedback
    from backend.app.local_workshop.timeline_bundler import _build_brand_theme_palette, prepare_flat_bundle

    fake_app = SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path))

    # 1. Flat engine: red color request (even with typo '已') resolves to #C8442C visual_restyle with clean Chinese summary (no ['...'])
    dec_flat = _ai_interpret_refine_feedback(
        fake_app,
        None,
        feedback_text="我希望页面已红色为主。",
        modality="video",
        engine_scheme="flat",
        current_overlay={},
        ts_comments=[],
    )
    assert dec_flat["action"] == "visual_restyle"
    assert dec_flat["brand_primary_color"] == "#C8442C"
    assert "[" not in dec_flat["summary"] and "]" not in dec_flat["summary"]

    # 2. Pixel engine (no HTML brand CSS): escalates to semantic_refine instead of spinning 0-AI
    dec_px = _ai_interpret_refine_feedback(
        fake_app,
        None,
        feedback_text="我希望页面已红色为主。",
        modality="video",
        engine_scheme="pixel",
        current_overlay={},
        ts_comments=[],
    )
    assert dec_px["action"] == "semantic_refine"

    # 3. Palette builder & prepare_flat_bundle embed real brand_palette into timeline-bundle plan.json
    bp_light = _build_brand_theme_palette("#C8442C", "light")
    bp_dark = _build_brand_theme_palette("#C8442C", "dark")
    assert bp_light is not None and bp_light["primary"] == "#C8442C" and bp_light["dark"] is False
    assert bp_dark is not None and bp_dark["dark"] is True

    work = tmp_path / "flat_brand_work"
    work.mkdir()
    with wave.open(str(work / "narration.wav"), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(b"\x00\x00" * 24000)
    (work / "captions.json").write_text(json.dumps([[0.0, 1.0, "测试红色主调平涂矢量"]]), encoding="utf-8")

    bundle = prepare_flat_bundle(
        work,
        {
            "title": "红色主题测试",
            "body": "测试红色主调平涂矢量",
            "brand_primary_color": "#C8442C",
            "brand_surface_mode": "light",
        },
        client_preprocess=True,
    )
    with tarfile.open(bundle["bundle_archive"], "r:gz") as tf:
        plan_member = tf.extractfile("plan.json")
        assert plan_member is not None
        plan_data = json.loads(plan_member.read().decode("utf-8"))
        assert plan_data["brand_palette"]["primary"] == "#C8442C"
        assert plan_data["brand_palette"]["dark"] is False


# ---------------------------------------------------------------------------
# 6. Thick-client presenter / ASR / social-card protocol alignment regressions
# ---------------------------------------------------------------------------

def test_presenter_dispatch_uses_asset_tokens_sha256_and_resolves_on_agent(tmp_path: Path):
    import hashlib
    from backend.app.local_workshop.packs import packs_root, save_pack_catalog

    work = tmp_path / "pm-proto-01"
    work.mkdir()
    src_bytes = b"fake-presenter-video-bytes"
    narr_bytes = b"fake-narration-wav-bytes"
    expl_bytes = b"fake-explainer-video-bytes"
    (work / "presenter-source.mp4").write_bytes(src_bytes)
    (work / "narration.wav").write_bytes(narr_bytes)
    (work / "explainer-source.mp4").write_bytes(expl_bytes)

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    proot = packs_root(data_dir)
    (proot / "pack-media-core-1.0.0-windows_x64.tar.gz").write_bytes(b"core-archive")
    (proot / "pack-fonts-cjk-1.0.0-noarch.tar.gz").write_bytes(b"fonts-archive")
    save_pack_catalog(
        data_dir,
        {
            "packs": {
                "pack-media-core": {
                    "latest_version": "1.0.0",
                    "artifacts": {
                        "windows_x64": {
                            "version": "1.0.0",
                            "platform": "windows_x64",
                            "relative_path": "pack-media-core-1.0.0-windows_x64.tar.gz",
                            "sha256": "a" * 64,
                            "size_bytes": 12345,
                            "download_path": "/internal/agents/plugin-packs/pack-media-core/1.0.0/windows_x64",
                        }
                    },
                },
                "pack-fonts-cjk": {
                    "latest_version": "1.0.0",
                    "artifacts": {
                        "noarch": {
                            "version": "1.0.0",
                            "platform": "noarch",
                            "relative_path": "pack-fonts-cjk-1.0.0-noarch.tar.gz",
                            "sha256": "b" * 64,
                            "size_bytes": 54321,
                            "download_path": "/internal/agents/plugin-packs/pack-fonts-cjk/1.0.0/noarch",
                        }
                    },
                },
            }
        },
    )

    plan, refs = build_presenter_dispatch_payload(
        data_dir=data_dir,
        job_id="pm-proto-01",
        pm_id="pm-proto-01",
        work_dir=work,
        title="个人养老金急用时能取吗",
        body="家里急用钱，个人养老金账户里有余额，能马上取出来吗？",
        aspect_ratio="16:9",
        has_explainer_transition=True,
        platform_key="windows_x64",
    )

    step_params = plan["steps"][0]["params"]
    assert step_params["input_file"] == "$ASSET:timeline_bundle__pm-proto-01__presenter-source.mp4"
    assert step_params["narration_file"] == "$ASSET:timeline_bundle__pm-proto-01__narration.wav"
    assert step_params["explainer_file"] == "$ASSET:timeline_bundle__pm-proto-01__explainer-source.mp4"

    ref_by_name = {r["filename"]: r for r in refs}
    assert ref_by_name["presenter-source.mp4"]["token"] == step_params["input_file"]
    assert ref_by_name["presenter-source.mp4"]["sha256"] == hashlib.sha256(src_bytes).hexdigest()
    assert ref_by_name["presenter-source.mp4"]["size_bytes"] == len(src_bytes)
    assert ref_by_name["presenter-source.mp4"]["download_path"] == "/internal/agents/assets/timeline_bundle__pm-proto-01__presenter-source.mp4"

    # ensure_packs must use `sha256` (matching SkillRunner.run_plan)
    assert len(plan["ensure_packs"]) == 2
    assert {p["pack_id"]: p["sha256"] for p in plan["ensure_packs"]} == {
        "pack-media-core": "a" * 64,
        "pack-fonts-cjk": "b" * 64,
    }

    # Verify VcatAgentRunner._resolve_media_for_mcp resolves BOTH $ASSET tokens and legacy placeholder aliases
    agent = VcatAgentRunner.__new__(VcatAgentRunner)
    downloaded: list[str] = []

    def _fake_download(action_id: str, ref: dict) -> str:
        downloaded.append(str(ref["asset_id"]))
        return str(work / str(ref["filename"]))

    agent._stream_download_asset = _fake_download
    resolved = agent._resolve_media_for_mcp("act-1", {"plan": plan}, refs)
    r_params = resolved["plan"]["steps"][0]["params"]
    assert r_params["input_file"] == str(work / "presenter-source.mp4")
    assert r_params["narration_file"] == str(work / "narration.wav")
    assert r_params["explainer_file"] == str(work / "explainer-source.mp4")
    assert len(downloaded) == 3

    # Legacy placeholder fallback
    downloaded.clear()
    legacy_resolved = agent._resolve_media_for_mcp(
        "act-2",
        {"plan": {"steps": [{"params": {"input_file": "@media:presenter_source"}}]}},
        [{"asset_id": "timeline_bundle__pm-proto-01__presenter-source.mp4", "filename": "presenter-source.mp4", "placeholder": "@media:presenter_source"}],
    )
    assert legacy_resolved["plan"]["steps"][0]["params"]["input_file"] == str(work / "presenter-source.mp4")
    assert downloaded == ["timeline_bundle__pm-proto-01__presenter-source.mp4"]


def test_dispatch_presenter_surfaces_error_message_and_standard_cloud_upload(tmp_path: Path, monkeypatch):
    import pytest
    from backend.app.db import AgentCommand
    from backend.app.pixel_media import RenderError, _dispatch_presenter_to_thick_client
    from backend.app.local_workshop import service as ws_service

    work = tmp_path / "pixel-media" / "pm-err-01"
    work.mkdir(parents=True)
    (work / "presenter-source.mp4").write_bytes(b"raw-video")

    captured: dict = {}

    class _FakeDB:
        def __init__(self, cmd_row):
            self._cmd = cmd_row

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def get(self, model, key):
            if model is AgentCommand:
                return self._cmd
            return None

        def commit(self):
            pass

    cmd_row = SimpleNamespace(
        id="cmd-1",
        status="failed",
        progress_json={"detail": "本机执行步骤 (1/1): media.presenter_package"},
        result_json={"ok": False, "status": "FAILED", "error_message": "数字人/口播底片文件不存在: @media:presenter_source"},
    )

    def _fake_enqueue(app, db, *, node_id, action_id, tool_name, arguments, media_refs=None):
        captured["arguments"] = arguments
        captured["media_refs"] = media_refs
        return cmd_row

    monkeypatch.setattr(ws_service, "enqueue_agent_workshop_command", _fake_enqueue)
    fake_app = SimpleNamespace(state=SimpleNamespace(data_dir=tmp_path, Session=lambda: _FakeDB(cmd_row)))
    client_info = {"node_id": "node-1", "node_name": "测试节点", "node_info": {"platform_key": "windows_x64"}}

    with pytest.raises(RenderError) as exc_info:
        _dispatch_presenter_to_thick_client(
            fake_app,
            work,
            {"title": "测试", "body": "正文内容", "aspect_ratio": "16:9", "packaging_mode": "enhanced"},
            lambda _s, _p: None,
            client_info=client_info,
        )
    # Must surface actual error_message instead of generic fallback
    assert "数字人/口播底片文件不存在: @media:presenter_source" in str(exc_info.value)

    # Verify standard cloud_upload format expected by vcat_agent._upload_workshop_artifacts
    cu = captured["arguments"]["cloud_upload"]
    assert cu["enabled"] is True
    assert set(cu["targets"].keys()) == {"video", "portrait", "landscape", "contact_sheet"}
    assert cu["targets"]["video"]["server_path"] == "/internal/agents/pixel-media/pm-err-01/artifact/video"

    # When status is succeeded but video.mp4 was never uploaded back, must fail explicitly instead of silently succeeding
    cmd_row.status = "succeeded"
    cmd_row.result_json = {"ok": True, "status": "SUCCEEDED", "payload": {"metrics": {}}}
    with pytest.raises(RenderError) as missing_exc:
        _dispatch_presenter_to_thick_client(
            fake_app,
            work,
            {"title": "测试", "body": "正文内容", "aspect_ratio": "16:9", "packaging_mode": "enhanced"},
            lambda _s, _p: None,
            client_info=client_info,
        )
    assert "video.mp4" in str(missing_exc.value)


def test_agent_upload_workshop_artifacts_supports_upload_by_filename_and_roles(tmp_path: Path):
    card1 = tmp_path / "card-01.png"
    card2 = tmp_path / "card-02.png"
    card1.write_bytes(b"\x89PNG-card1")
    card2.write_bytes(b"\x89PNG-card2")

    put_calls: list[tuple[str, bytes]] = []

    class _FakeResp:
        status_code = 200
        headers = {"content-type": "application/json"}

        def raise_for_status(self):
            pass

        def json(self):
            return {"ok": True}

    class _FakeClient:
        def put(self, url, *, content, headers, timeout=None):
            put_calls.append((url, content))
            return _FakeResp()

    agent = VcatAgentRunner.__new__(VcatAgentRunner)
    agent._server_client = _FakeClient()
    agent.server_url = "https://example.invalid"
    agent._srv_headers = lambda: {}
    agent._report_progress = lambda *a, **k: None

    run_res = {
        "outputs": [
            {"filename": "card-01.png", "local_path": str(card1), "mime_type": "image/png"},
            {"filename": "card-02.png", "local_path": str(card2), "mime_type": "image/png"},
        ],
        "metrics": {},
    }
    uploaded = agent._upload_workshop_artifacts(
        "act-sc-1",
        run_res,
        {
            "enabled": True,
            "upload_base": "/internal/agents/social-cards/job-1/artifact",
            "upload_by_filename": True,
        },
    )
    assert set(uploaded.keys()) == {"card-01.png", "card-02.png"}
    assert [u for u, _ in put_calls] == [
        "/internal/agents/social-cards/job-1/artifact/card-01.png",
        "/internal/agents/social-cards/job-1/artifact/card-02.png",
    ]


def test_client_asr_plan_emits_sha256_and_audio_file(tmp_path: Path):
    from backend.app.local_workshop.client_asr import build_local_asr_transcribe_plan
    from backend.app.local_workshop.packs import packs_root, save_pack_catalog

    proot = packs_root(tmp_path)
    (proot / "pack-media-core-1.0.0-macos_arm64.tar.gz").write_bytes(b"core-archive")
    save_pack_catalog(
        tmp_path,
        {
            "packs": {
                "pack-media-core": {
                    "latest_version": "1.0.0",
                    "artifacts": {
                        "macos_arm64": {
                            "version": "1.0.0",
                            "platform": "macos_arm64",
                            "relative_path": "pack-media-core-1.0.0-macos_arm64.tar.gz",
                            "sha256": "c" * 64,
                            "size_bytes": 1000,
                            "download_path": "/internal/agents/plugin-packs/pack-media-core/1.0.0/macos_arm64",
                        }
                    },
                }
            }
        },
    )
    plan = build_local_asr_transcribe_plan(
        data_dir=tmp_path,
        job_id="asr-1",
        input_file_ref="$ASSET:asr_staging__tok123__media.wav",
        is_video=False,
        platform_key="macos_arm64",
    )
    assert plan["ensure_packs"][0]["sha256"] == "c" * 64
    assert plan["steps"][0]["params"]["audio_file"] == "$ASSET:asr_staging__tok123__media.wav"
    assert plan["steps"][0]["params"]["input_file"] == "$ASSET:asr_staging__tok123__media.wav"
