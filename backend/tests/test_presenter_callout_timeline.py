"""Regression tests for enhanced presenter keypoint callout timeline alignment & bounds safety."""
from __future__ import annotations

import json
from pathlib import Path
import wave

from backend.app.local_workshop.presenter_pipeline import build_presenter_dispatch_payload
from backend.tests.test_writer_profiles import env  # noqa: F401
from executor import skill_runtime as sr


def _write_silent_wav(path: Path, *, duration_sec: float, sample_rate: int = 8000) -> None:
    nframes = int(round(duration_sec * sample_rate))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * nframes)


def test_presenter_dispatch_uses_real_wav_duration_and_auto_loads_captions(tmp_path: Path):
    data_dir = tmp_path / "data"
    work_dir = data_dir / "pixel-media" / "pm_callout_01"
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "presenter-source.mp4").write_bytes(b"fake-mp4-bytes")
    # Real audio is 47.8s, while body length (~265 chars / 4.2 ≈ 63s) would have overestimated to ~63s
    _write_silent_wav(work_dir / "narration.wav", duration_sec=47.8)
    (work_dir / "captions.json").write_text(
        json.dumps(
            [
                [0.0, 4.2, "家里急用钱，个人养老金能取吗？"],
                [4.2, 12.5, "关键结论：得看您是否符合领取条件。"],
                [42.0, 47.8, "总结建议：缴费前问清楚这笔钱什么时候能领。"],
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    body = (
        "家里急用钱，个人养老金能取吗？"
        "关键结论，得看您是否符合法定领取条件，平时不能随存随取。"
        "您可以把个人养老金账户想成一只专门的存钱柜，每年最多存12000元享受税优。"
        "柜子里的产品到期了，钱也还在封闭账户里，第一要到退休年龄，第二完全丧失劳动能力，第三出国定居。"
        "另外遇到大病支出或失业等特殊情形，具体也要看当年最新政策口径。"
        "总结建议：缴费前一定问清楚这笔钱什么时候能领，别把救命钱锁进长周期账户里！"
    )

    plan, _ = build_presenter_dispatch_payload(
        data_dir=data_dir,
        job_id="pm_callout_01",
        pm_id="pm_callout_01",
        work_dir=work_dir,
        title="个人养老金急用时能取吗",
        body=body,
        packaging_mode="enhanced",
    )
    params = plan["steps"][0]["params"]
    assert abs(params["duration_sec"] - 47.8) < 0.05
    assert len(params["captions"]) == 3
    assert params["captions"][-1]["end_sec"] == 47.8
    assert params["callouts"]
    for c in params["callouts"]:
        assert 0.0 < c["start_sec"] < c["end_sec"] <= 47.8


def test_presenter_dispatch_falls_back_to_captions_end_when_wav_absent(tmp_path: Path):
    data_dir = tmp_path / "data"
    work_dir = data_dir / "pixel-media" / "pm_callout_02"
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "presenter-source.mp4").write_bytes(b"fake-mp4-bytes")
    (work_dir / "captions.json").write_text(
        json.dumps(
            [
                [0.0, 5.0, "开篇核心提示。"],
                [5.0, 31.5, "结尾总结要点，记住三条底线。"],
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    plan, _ = build_presenter_dispatch_payload(
        data_dir=data_dir,
        job_id="pm_callout_02",
        pm_id="pm_callout_02",
        work_dir=work_dir,
        title="家庭医疗险三条底线",
        body="开篇核心提示。" + ("这是一段很长的口播文案内容，如果按字数估算会超过六十秒。" * 6) + "总结建议：记住三条底线。",
        packaging_mode="enhanced",
    )
    params = plan["steps"][0]["params"]
    assert abs(params["duration_sec"] - 31.5) < 0.05
    for c in params["callouts"]:
        assert 0.0 < c["start_sec"] < c["end_sec"] <= 31.5


def test_client_normalize_presenter_callouts_rescales_overestimated_timeline():
    # Exact production incident from pm-presenter-1f391cd0839f48e8bc3c5080a34516c6-d0fd22:
    # planned ~62s, actual video 47.84s, kp_5 originally started at 58.8s (> 47.84s)
    raw_callouts = [
        {"id": "kp_1", "tag": "开篇核心", "label": "家里急用钱", "start_sec": 0.35, "end_sec": 3.75},
        {"id": "kp_2", "tag": "关键结论", "label": "得看您是否符合领取条件", "start_sec": 6.22, "end_sec": 9.62},
        {"id": "kp_3", "tag": "关键结论", "label": "您可以把个人养老金账户想成一只存钱柜", "start_sec": 10.77, "end_sec": 14.17},
        {"id": "kp_4", "tag": "关键结论", "label": "柜子里的产品到期了", "start_sec": 15.32, "end_sec": 18.72},
        {"id": "kp_5", "tag": "总结要点", "label": "缴费前问清楚这笔钱什么时候能领", "start_sec": 58.8, "end_sec": 61.8},
    ]

    normalized = sr._normalize_presenter_callouts(
        raw_callouts,
        actual_duration_sec=47.84,
        planned_duration_sec=62.0,
    )
    assert len(normalized) == 5
    prev_end = 0.0
    for card in normalized:
        assert 0.1 <= card["start_sec"] < card["end_sec"] <= 47.84
        assert card["end_sec"] - card["start_sec"] >= 1.2
        assert card["start_sec"] >= prev_end
        prev_end = card["end_sec"]

    # Ending summary card must remain visible near the end of the 47.84s video
    kp5 = normalized[-1]
    assert kp5["id"] == "kp_5"
    assert 42.0 <= kp5["start_sec"] < kp5["end_sec"] <= 47.84


def test_client_normalize_presenter_callouts_handles_very_short_video_and_reversed_bounds():
    raw_callouts = [
        {"id": "kp_1", "tag": "开篇", "label": "第一点", "start_sec": 10.0, "end_sec": 5.0},
        {"id": "kp_2", "tag": "总结", "label": "第二点", "start_sec": 25.0, "end_sec": 28.0},
    ]
    normalized = sr._normalize_presenter_callouts(
        raw_callouts,
        actual_duration_sec=3.0,
        planned_duration_sec=30.0,
    )
    assert len(normalized) >= 1
    for card in normalized:
        assert 0.0 < card["start_sec"] < card["end_sec"] <= 3.0
        assert card["end_sec"] - card["start_sec"] >= 0.3


def test_pixel_enqueue_auto_preflight_blocks_missing_or_offline_client_with_409(env, monkeypatch):  # noqa: F811
    import hashlib
    from backend.app import pixel_media
    from backend.app.db import ExecutorNode, Record, now

    app, client, ip, _ = env
    me = client.get("/api/auth/me").json()
    draft = client.post(
        "/api/drafts",
        json={"ip_id": ip["id"], "title": "家庭医疗险看哪三条底线", "body": "买医疗险看三条底线，第一看保证续保，第二看外购药，第三看免赔额。"},
    ).json()
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={"version": draft["version"]}).is_success
    assert client.put(
        "/api/settings",
        json={
            "pixel_media": {"enabled": True},
            "minimax_tts": {"enabled": True, "api_key": "mm-test-key", "model": "speech-2.8-hd"},
        },
    ).is_success
    monkeypatch.setattr(pixel_media, "markmap_runtime_ready", lambda: True)
    monkeypatch.setattr(pixel_media, "render_ready", lambda: True)

    # 1) User has 0 paired nodes -> config reports no_paired_node & explicit auto returns 409 with 0 queued records
    cfg0 = client.get("/api/assets/pixel/config").json()
    assert cfg0["client_timeline_node"] is None
    assert cfg0["client_timeline_status"]["online"] is False
    assert cfg0["client_timeline_status"]["reason"] == "no_paired_node"

    r_block0 = client.post(
        "/api/assets/pixel",
        data={
            "draft_id": draft["id"],
            "version": str(draft["version"]),
            "scheme": "markmap",
            "variant": "mindmap",
            "voice": "male",
            "render_mode": "auto",
        },
    )
    assert r_block0.status_code == 409, r_block0.text
    assert "尚未配对本机执行端" in r_block0.json()["detail"]
    with app.state.Session() as db:
        assert db.query(Record).filter(Record.kind == "pixel_media_jobs").count() == 0

    # 2) User has an offline node -> config reports nodes_offline & auto returns 409 naming the node
    with app.state.Session() as db:
        db.add(
            ExecutorNode(
                id="node_admin_offline",
                name="管理员测试机",
                node_scope="client_local",
                transport_mode="agent_relay",
                owner_user_id=me["id"],
                secret_hash=hashlib.sha256(b"sec1").hexdigest(),
                status="offline",
                last_heartbeat_at="2026-01-01T00:00:00+00:00",
                capabilities_json={"supports_local_workshop": True, "supported_ops": ["render.timeline_video"]},
                created_at=now(),
                updated_at=now(),
            )
        )
        db.commit()

    cfg1 = client.get("/api/assets/pixel/config").json()
    assert cfg1["client_timeline_status"]["reason"] == "nodes_offline"
    assert "管理员测试机" in cfg1["client_timeline_status"]["offline_node_names"]

    r_block1 = client.post(
        "/api/assets/pixel",
        data={
            "draft_id": draft["id"],
            "version": str(draft["version"]),
            "scheme": "markmap",
            "variant": "mindmap",
            "voice": "male",
            "render_mode": "auto",
        },
    )
    assert r_block1.status_code == 409, r_block1.text
    assert "管理员测试机" in r_block1.json()["detail"]

    # 3) Explicit cloud_only bypasses client check cleanly (202)
    r_cloud = client.post(
        "/api/assets/pixel",
        data={
            "draft_id": draft["id"],
            "version": str(draft["version"]),
            "scheme": "markmap",
            "variant": "mindmap",
            "voice": "male",
            "render_mode": "cloud_only",
        },
    )
    assert r_cloud.status_code == 202, r_cloud.text
    assert r_cloud.json()["render_mode"] == "cloud_only"

    # 4) Once node comes online with workshop_ready + supported_ops, auto succeeds (202)
    draft2 = client.post(
        "/api/drafts",
        json={"ip_id": ip["id"], "title": "在线客户端直通测试", "body": "客户端上线后应当直接放行入队。"},
    ).json()
    assert client.post(f"/api/drafts/{draft2['id']}/approve", json={"version": draft2["version"]}).is_success
    with app.state.Session() as db:
        node = db.get(ExecutorNode, "node_admin_offline")
        node.status = "online"
        node.last_heartbeat_at = now()
        node.capabilities_json = {
            "supports_local_workshop": True,
            "supported_ops": ["render.timeline_video", "render.pixel_video", "media.presenter_package"],
            "timeline_video_engines": ["flat", "markmap", "lanshu", "pixel"],
            "platform_key": "macos_arm64",
        }
        db.commit()

    cfg2 = client.get("/api/assets/pixel/config").json()
    assert cfg2["client_timeline_status"]["online"] is True
    assert cfg2["client_timeline_status"]["reason"] == "online"
    r_ok = client.post(
        "/api/assets/pixel",
        data={
            "draft_id": draft2["id"],
            "version": str(draft2["version"]),
            "scheme": "markmap",
            "variant": "mindmap",
            "voice": "male",
            "render_mode": "auto",
        },
    )
    assert r_ok.status_code == 202, r_ok.text
    assert r_ok.json()["render_mode"] == "auto"


def test_pixel_and_card_status_return_tree_summary(tmp_path):
    """GET /api/assets/pixel and GET /api/assets/cards/{id}/status expose tree_summary per modality."""
    from fastapi.testclient import TestClient
    from backend.app.db import Record, now
    from backend.app.main import create_app

    app = create_app(tmp_path)
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).is_success
    team = client.post("/api/teams", json={"name": "树摘要测试团队"}).json()
    ip = client.post("/api/ips", json={"name": "树摘要IP", "team_id": team["id"]}).json()
    draft = client.post(
        "/api/drafts",
        json={"ip_id": ip["id"], "title": "版本树摘要测试稿", "body": "测试视频与卡片模式的版本树统计。"},
    ).json()
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={"version": draft["version"]}).is_success

    # Empty initially
    p0 = client.get("/api/assets/pixel", params={"draft_id": draft["id"], "version": draft["version"]}).json()
    assert p0["tree_summary"] == {"node_count": 0, "active_count": 0, "latest_at": None}
    c0 = client.get(f"/api/assets/cards/{draft['id']}/status", params={"version": draft["version"]}).json()
    assert c0["tree_summary"] == {"node_count": 0, "active_count": 0, "latest_at": None}

    with app.state.Session.begin() as db:
        owner_id = db.get(Record, draft["id"]).owner_id
        ts1 = "2027-01-02T10:00:00+08:00"
        ts2 = "2027-01-02T10:05:00+08:00"
        db.add_all([
            Record(
                id="tn-video-1",
                kind="draft_media_tree_nodes",
                owner_id=owner_id,
                created_at=ts1,
                updated_at=ts1,
                payload={
                    "draft_id": draft["id"],
                    "draft_version": draft["version"],
                    "modality": "video",
                    "demo_status": "succeeded",
                    "final_exports": [],
                },
            ),
            Record(
                id="tn-video-2",
                kind="draft_media_tree_nodes",
                owner_id=owner_id,
                created_at=ts2,
                updated_at=ts2,
                payload={
                    "draft_id": draft["id"],
                    "draft_version": draft["version"],
                    "modality": "video",
                    "demo_status": "running",
                    "final_exports": [],
                },
            ),
            Record(
                id="tn-card-1",
                kind="draft_media_tree_nodes",
                owner_id=owner_id,
                created_at=ts1,
                updated_at=ts1,
                payload={
                    "draft_id": draft["id"],
                    "draft_version": draft["version"],
                    "modality": "card",
                    "demo_status": "succeeded",
                    "final_exports": [],
                },
            ),
        ])

    p1 = client.get("/api/assets/pixel", params={"draft_id": draft["id"], "version": draft["version"]}).json()
    assert p1["tree_summary"] == {"node_count": 2, "active_count": 1, "latest_at": ts2}
    c1 = client.get(f"/api/assets/cards/{draft['id']}/status", params={"version": draft["version"]}).json()
    assert c1["tree_summary"] == {"node_count": 1, "active_count": 0, "latest_at": ts1}


