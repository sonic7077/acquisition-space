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


def test_demo_tree_projects_classic_records_supports_dual_retry_and_last_attach_wins(tmp_path):
    """Unified Demo Tree shows both native and classic records, supports retrying failed nodes
    from both modes, keeps classic mode isolated, and enforces Last-Attach-Wins for publish."""
    from fastapi.testclient import TestClient
    from backend.app.db import Record, User, now
    from backend.app.main import create_app
    from backend.app.pixel_media import job_root

    app = create_app(tmp_path)
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).is_success
    team = client.post("/api/teams", json={"name": "双模式融合测试团队"}).json()
    ip = client.post("/api/ips", json={"name": "双模式融合IP", "team_id": team["id"]}).json()
    draft = client.post(
        "/api/drafts",
        json={
            "ip_id": ip["id"],
            "skill": "original-video-writer",
            "title": "新老融合测试短视频",
            "body": "测试 Demo 树融合展示老模式记录、双模式失败重试以及后关联覆盖生效。",
        },
    ).json()
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={"version": draft["version"]}).is_success

    # Create a succeeded classic job (with video.mp4 on disk), a failed classic job, and a failed native node
    classic_ok_id = "classic-ok-1"
    classic_fail_id = "classic-fail-2"
    native_fail_id = "mtn-native-fail-1"
    native_ok_id = "mtn-native-ok-2"
    c_work = job_root(app, classic_ok_id)
    c_work.mkdir(parents=True, exist_ok=True)
    (c_work / "video.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"classic-video")

    # Prepare a fake unified export file on disk for native_ok_id
    u_export_rel = f"{native_ok_id}/exp-1/unified-final.mp4"
    u_export_file = app.state.data_dir / "media-studio-tree" / u_export_rel
    u_export_file.parent.mkdir(parents=True, exist_ok=True)
    u_export_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"unified-video")

    with app.state.Session.begin() as db:
        owner_id = db.get(Record, draft["id"]).owner_id
        db.add_all([
            Record(
                id=classic_ok_id,
                kind="pixel_media_jobs",
                ip_id=ip["id"],
                owner_id=owner_id,
                created_at="2027-01-02T10:00:00+08:00",
                updated_at="2027-01-02T10:00:00+08:00",
                payload={
                    "draft_id": draft["id"],
                    "version": draft["version"],
                    "status": "ready",
                    "progress": 100,
                    "scheme": "markmap",
                    "variant": "mindmap",
                    "voice": "male",
                    "aspect_ratio": "16:9",
                    "render_mode": "auto",
                    "requested_by": owner_id,
                },
            ),
            Record(
                id=classic_fail_id,
                kind="pixel_media_jobs",
                ip_id=ip["id"],
                owner_id=owner_id,
                created_at="2027-01-02T10:02:00+08:00",
                updated_at="2027-01-02T10:02:00+08:00",
                payload={
                    "draft_id": draft["id"],
                    "version": draft["version"],
                    "status": "failed",
                    "progress": 40,
                    "error": "本机渲染超时",
                    "scheme": "markmap",
                    "variant": "mindmap",
                    "voice": "male",
                    "aspect_ratio": "16:9",
                    "render_mode": "auto",
                    "calibration_of": classic_ok_id,
                    "requested_by": owner_id,
                },
            ),
            Record(
                id=native_fail_id,
                kind="draft_media_tree_nodes",
                owner_id=owner_id,
                created_at="2027-01-02T10:01:00+08:00",
                updated_at="2027-01-02T10:01:00+08:00",
                payload={
                    "node_id": native_fail_id,
                    "parent_node_id": "",
                    "version_label": "V1",
                    "draft_id": draft["id"],
                    "draft_version": draft["version"],
                    "modality": "video",
                    "skill_id": "workshop-media-video-local",
                    "effective_skill_id": "workshop-media-video-local",
                    "skill_name": "本机快速合片",
                    "channel_type": "initial",
                    "demo_job_id": "",
                    "demo_status": "failed",
                    "demo_error": "云端准备超时",
                    "demo_outputs": [],
                    "final_exports": [],
                    "style_overlay": {"aspect_ratio": "16:9"},
                },
            ),
            Record(
                id=native_ok_id,
                kind="draft_media_tree_nodes",
                owner_id=owner_id,
                created_at="2027-01-02T10:03:00+08:00",
                updated_at="2027-01-02T10:03:00+08:00",
                payload={
                    "node_id": native_ok_id,
                    "parent_node_id": "",
                    "version_label": "V2",
                    "draft_id": draft["id"],
                    "draft_version": draft["version"],
                    "modality": "video",
                    "skill_id": "workshop-media-video-local",
                    "effective_skill_id": "workshop-media-video-local",
                    "skill_name": "本机快速合片",
                    "channel_type": "initial",
                    "demo_job_id": "",
                    "demo_status": "succeeded",
                    "demo_outputs": [],
                    "final_exports": [
                        {
                            "export_id": "exp-1",
                            "preset_id": "douyin_portrait_1080p",
                            "preset_label": "抖音竖屏",
                            "platform": "抖音",
                            "status": "succeeded",
                            "outputs": [
                                {
                                    "modality": "video",
                                    "filename": "unified-final.mp4",
                                    "server_rel_path": u_export_rel,
                                    "storage_mode": "server",
                                }
                            ],
                        }
                    ],
                    "style_overlay": {"aspect_ratio": "9:16"},
                },
            ),
        ])

    # 1) Demo tree returns BOTH native + projected classic nodes; classic API only sees classic
    tree = client.get(
        f"/api/media-studio/drafts/{draft['id']}/tree",
        params={"modality": "video", "version": draft["version"]},
    ).json()
    by_id = {n["node_id"]: n for n in tree["nodes"]}
    assert f"classic:{classic_ok_id}" in by_id
    assert f"classic:{classic_fail_id}" in by_id
    assert native_fail_id in by_id
    assert native_ok_id in by_id
    assert by_id[f"classic:{classic_ok_id}"]["version_label"] == "C1"
    assert by_id[f"classic:{classic_fail_id}"]["version_label"] == "C1.1"
    assert by_id[f"classic:{classic_fail_id}"]["parent_node_id"] == f"classic:{classic_ok_id}"

    classic_status = client.get(
        "/api/assets/pixel",
        params={"draft_id": draft["id"], "version": draft["version"]},
    ).json()
    assert all(not str(v["id"]).startswith("mtn-") for v in classic_status["versions"])
    assert classic_status["job"]["id"] == classic_fail_id

    # 2) Retry failed classic node from Demo Tree: auto fails 409 without online client, force_cloud=True succeeds!
    r_retry_409 = client.post(f"/api/media-studio/nodes/classic:{classic_fail_id}/retry-demo", json={})
    assert r_retry_409.status_code == 409
    r_retry_ok = client.post(
        f"/api/media-studio/nodes/classic:{classic_fail_id}/retry-demo",
        json={"force_cloud": True},
    )
    assert r_retry_ok.status_code == 200, r_retry_ok.text
    retried_body = r_retry_ok.json()
    assert retried_body["job"]["status"] == "queued"
    assert retried_body["job"]["render_mode"] == "cloud_only"
    # Old failed record is superseded/hidden in tree, new queued retry appears in tree
    new_classic_nid = f"classic:{retried_body['job']['id']}"
    retried_ids = {n["node_id"] for n in retried_body["nodes"]}
    assert f"classic:{classic_fail_id}" not in retried_ids
    assert new_classic_nid in retried_ids

    # Mark the newly queued job failed so we can test classic attach without active-job block, and test dismiss
    with app.state.Session.begin() as db:
        jrow = db.get(Record, retried_body["job"]["id"])
        jrow.payload = {**jrow.payload, "status": "failed", "error": "模拟再次失败"}
    r_del = client.delete(f"/api/media-studio/nodes/{new_classic_nid}")
    assert r_del.status_code == 200, r_del.text
    assert new_classic_nid not in {n["node_id"] for n in r_del.json()["nodes"]}

    # 3) Last-Attach-Wins: attach classic C1 first, then deliver unified V2 export -> schedule_media picks unified V2!
    r_attach_c = client.post(f"/api/media-studio/nodes/classic:{classic_ok_id}/attach-classic", json={"covers": []})
    assert r_attach_c.status_code == 200, r_attach_c.text
    with app.state.Session() as db:
        admin_u = db.query(User).filter(User.username == "admin").first()
        drow = db.get(Record, draft["id"])
        media_after_classic = app.state.ops_service.schedule_media(db, admin_u, drow)
        assert media_after_classic["video"].payload["filename"].endswith(".mp4")
        assert media_after_classic["video"].payload.get("source_type") == "ai_generated"

    r_deliver_u = client.post(
        f"/api/media-studio/nodes/{native_ok_id}/exports/exp-1/deliver",
        json={},
    )
    assert r_deliver_u.status_code == 200, r_deliver_u.text
    with app.state.Session() as db:
        admin_u = db.query(User).filter(User.username == "admin").first()
        drow = db.get(Record, draft["id"])
        c_after = db.get(Record, classic_ok_id)
        assert c_after.payload["status"] == "ready"  # demoted cleanly
        media_after_unified = app.state.ops_service.schedule_media(db, admin_u, drow)
        assert media_after_unified["video"].payload["filename"] == "unified-final.mp4"
        assert media_after_unified["video"].payload.get("source") == "unified_media_studio"

    # 4) Native node failed without demo_job_id: auto requires online client (409), not old "不支持断点重试"
    r_native_409 = client.post(f"/api/media-studio/nodes/{native_fail_id}/retry-demo", json={})
    assert r_native_409.status_code == 409
    assert "不支持断点重试" not in r_native_409.text


def test_local_render_queue_merges_pm_presenter_and_timeline_commands(tmp_path):
    """pm-presenter-* sub-commands must be claimed by their parent pixel_media_jobs row
    instead of showing up as a duplicate '本机内容制作' row in the global render queue."""
    from fastapi.testclient import TestClient
    from backend.app.db import AgentCommand, ExecutorNode, Record, User
    from backend.app.main import create_app

    app = create_app(tmp_path)
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).is_success
    team = client.post("/api/teams", json={"name": "队列归并测试团队"}).json()
    ip = client.post("/api/ips", json={"name": "队列归并IP", "team_id": team["id"]}).json()
    draft = client.post(
        "/api/drafts",
        json={"ip_id": ip["id"], "title": "导图转场数字人测试", "body": "测试队列归并。"},
    ).json()

    job_id = "pm-merge-test-001"
    with app.state.Session.begin() as db:
        admin_u = db.query(User).filter(User.username == "admin").first()
        db.add(ExecutorNode(
            id="node-merge-1",
            name="测试本机",
            node_scope="client_local",
            transport_mode="agent_relay",
            owner_user_id=admin_u.id,
            secret_hash="h",
            status="online",
            capabilities_json={"supports_local_workshop": True},
            created_at="2027-01-02T09:00:00+00:00",
            updated_at="2027-01-02T09:00:00+00:00",
        ))
        db.add(Record(
            id=job_id,
            kind="pixel_media_jobs",
            ip_id=ip["id"],
            owner_id=admin_u.id,
            created_at="2027-01-02T09:05:00+00:00",
            updated_at="2027-01-02T09:11:36+00:00",
            payload={
                "draft_id": draft["id"],
                "version": draft["version"],
                "status": "failed",
                "scheme": "markmap",
                "variant": "mindmap",
                "transition_person": "self",
                "render_node_name": "测试本机",
                "error": "本机数字人后期包装失败: The read operation timed out",
                "requested_by": admin_u.id,
            },
        ))
        db.add_all([
            AgentCommand(
                id="cmd-tl-1",
                action_id=f"pm-timeline-{job_id}-aaaaaa",
                node_id="node-merge-1",
                tool_name="skill_plan_run",
                arguments_json={"job_id": job_id},
                media_refs_json=[],
                status="succeeded",
                created_at="2027-01-02T09:06:57+00:00",
                updated_at="2027-01-02T09:08:26+00:00",
                finished_at="2027-01-02T09:08:26+00:00",
            ),
            AgentCommand(
                id="cmd-pres-1",
                action_id=f"pm-presenter-{job_id}-bbbbbb",
                node_id="node-merge-1",
                tool_name="skill_plan_run",
                arguments_json={"job_id": job_id},
                media_refs_json=[],
                status="failed",
                result_json={"error_message": "The read operation timed out"},
                created_at="2027-01-02T09:09:35+00:00",
                updated_at="2027-01-02T09:11:36+00:00",
                finished_at="2027-01-02T09:11:36+00:00",
            ),
        ])

    q = client.get("/api/admin/local-workshop/queue").json()
    items = [*(q.get("running") or []), *(q.get("queued") or []), *(q.get("recent_done") or [])]
    assert len(items) == 1, f"expected 1 merged item, got {items}"
    assert items[0]["job_id"] == f"pm:{job_id}"
    assert items[0]["status"] == "failed"
    assert items[0]["elapsed_sec"] == 121  # 09:09:35 -> 09:11:36 (latest step duration, not stale start)


def test_chanjing_auto_scope_and_error_message_not_truncated(tmp_path):
    """1) resolve_chanjing_audio_credentials_for_job(scope='auto') prefers verified personal creds;
    2) chanjing.error_message puts msg first so business error is never truncated."""
    from fastapi.testclient import TestClient
    from backend.app.chanjing_person import user_chanjing_key
    from backend.app.chanjing_voice import resolve_chanjing_audio_credentials_for_job
    from backend.app.db import Record, User
    from backend.app.integrations.chanjing import ChanjingError, error_message
    from backend.app.main import create_app

    err = ChanjingError(
        "数字人业务请求失败，已停止",
        path="/create_audio_task",
        method="POST",
        http_status=200,
        code=50000,
        trace_id="0a70069691c390ee9f71c3968abc3130",
        msg="音色不存在或无权使用",
    )
    formatted = error_message(err)
    assert "msg=音色不存在或无权使用" in formatted
    assert formatted.index("msg=") < formatted.index("trace_id=")
    assert "msg=音色不存在或无权使用" in formatted[:120]

    app = create_app(tmp_path)
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).is_success
    with app.state.Session.begin() as db:
        admin_u = db.query(User).filter(User.username == "admin").first()
        # Configure system framevideo creds
        sys_row = db.get(Record, "system-settings")
        sys_p = dict((sys_row.payload if sys_row else {}) or {})
        sys_p["framevideo"] = {
            "enabled": True,
            "app_id": "sys-app",
            "secret_key_encrypted": app.state.secrets.encrypt("sys-sec"),
            "audio_verified": True,
            "audio_verified_app_id": "sys-app",
            "audio_common_count": 5,
        }
        if sys_row:
            sys_row.payload = sys_p
        else:
            db.add(Record(id="system-settings", kind="system-settings", payload=sys_p))
        # Configure verified personal Chanjing creds for admin
        db.add(Record(
            id=user_chanjing_key(admin_u.id),
            kind="user_chanjing_settings",
            owner_id=admin_u.id,
            payload={
                "enabled": True,
                "app_id": "personal-app",
                "secret_key_encrypted": app.state.secrets.encrypt("personal-sec"),
                "audio_verified": True,
                "audio_verified_app_id": "personal-app",
                "audio_custom_count": 1,
                "voice_id": "C-personal-ss",
                "voice_name": "ss",
                "voice_source": 0,
            },
        ))
    with app.state.Session() as db:
        admin_u = db.query(User).filter(User.username == "admin").first()
        assert resolve_chanjing_audio_credentials_for_job(db, admin_u.id, "auto", app.state.secrets) == (
            "personal-app", "personal-sec"
        )
        assert resolve_chanjing_audio_credentials_for_job(db, admin_u.id, "system", app.state.secrets) == (
            "sys-app", "sys-sec"
        )


def test_studio_delegates_framevideo_to_classic_and_honors_card_params(tmp_path):
    """1) Selecting copy-framevideo-compositor in Unified Studio delegates to classic pixel_media (not silent PPT);
    2) Card modality honors card_count, moments_single, cover_title, and short_title."""
    from fastapi.testclient import TestClient
    from backend.app.local_workshop.media_tree import _build_initial_content_manifest
    from backend.app.main import create_app

    # Card manifest honors moments_single + cover_title + short_title + card_count
    m_single = _build_initial_content_manifest(
        title="原标题",
        body="第一段要点说明。\n第二段要点说明。\n第三段要点说明。\n第四段要点说明。",
        modality="card",
        max_items=6,
        moments_single=True,
        cover_title="自定义封面主标题",
        short_title="短标题金句",
    )
    assert len(m_single["cards"]) == 1
    assert m_single["cards"][0]["heading"] == "自定义封面主标题"
    assert m_single["cards"][0]["footer"] == "短标题金句"

    m_multi = _build_initial_content_manifest(
        title="原标题",
        body="\n".join(f"第{i}条保险知识拆解内容足够长用来切分多页卡片。" for i in range(1, 15)),
        modality="card",
        max_items=7,
        moments_single=False,
        cover_title="多图标题",
        short_title="核心速览",
    )
    assert 2 <= len(m_multi["cards"]) <= 7
    assert m_multi["cards"][0]["heading"] == "多图标题"
    assert m_multi["cards"][0]["eyebrow"] == "核心速览"

    # Framevideo delegation hits real pixel_media validation (409 when Chanjing not configured) instead of silent PPT!
    app = create_app(tmp_path)
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).is_success
    team = client.post("/api/teams", json={"name": "数字人委托测试团队"}).json()
    ip = client.post("/api/ips", json={"name": "数字人委托IP", "team_id": team["id"]}).json()
    draft = client.post(
        "/api/drafts",
        json={"ip_id": ip["id"], "title": "数字人口播委托测试", "body": "测试统一工作台选数字人口播不再掉进无声PPT。"},
    ).json()
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={"version": draft["version"]}).is_success
    resp = client.post(
        f"/api/media-studio/drafts/{draft['id']}/nodes",
        json={
            "modality": "video",
            "draft_version": draft["version"],
            "skill_id": "copy-framevideo-compositor",
            "style_overlay": {"voice": "female", "digital_person": "public", "packaging_mode": "enhanced"},
            "force_server_fallback": True,
        },
    )
    # Without Chanjing/MiniMax configured, classic pixel_media returns 409 (proving it delegated to real pixel_media, not silent PPT!)
    assert resp.status_code == 409, resp.text


def test_classic_presenter_zero_credit_repackage_in_demo_tree(tmp_path, monkeypatch):
    """Strategy 1: Pure digital-human classic node exposes `classic_has_presenter_source` in Demo Tree
    and supports 0-Chanjing-credit re-packaging while preserving `presenter-source.mp4` forever."""
    from fastapi.testclient import TestClient
    from backend.app.db import Record, now
    from backend.app.local_workshop import presenter_pipeline
    from backend.app.main import create_app
    from backend.app.pixel_media import KIND as PIXEL_JOB_KIND, job_root

    app = create_app(tmp_path)
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).is_success
    team = client.post("/api/teams", json={"name": "数字人重包装团队"}).json()
    ip = client.post("/api/ips", json={"name": "数字人重包装IP", "team_id": team["id"]}).json()
    draft = client.post(
        "/api/drafts",
        json={"ip_id": ip["id"], "title": "数字人原片零费用重包装", "body": "保留高清原片支持无限次零费用调整包装样式。"},
    ).json()
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={"version": draft["version"]}).is_success

    job_id = "pm-fv-repkg-001"
    work = job_root(app, job_id)
    work.mkdir(parents=True, exist_ok=True)
    raw_bytes = b"RAW_CHANJING_PRESENTER_SOURCE_MP4_" * 64
    (work / "presenter-source.mp4").write_bytes(raw_bytes)
    (work / "video.mp4").write_bytes(b"INITIAL_PACKAGED_ENHANCED_MP4")
    with app.state.Session.begin() as db:
        db.add(Record(
            id=job_id,
            kind=PIXEL_JOB_KIND,
            payload={
                "draft_id": draft["id"],
                "version": draft["version"],
                "scheme": "framevideo",
                "variant": "presenter",
                "status": "ready",
                "progress": 100,
                "voice": "female",
                "title": draft["title"],
                "body": draft["body"],
                "packaging_mode": "enhanced",
                "accent_color": "#226448",
                "aspect_ratio": "16:9",
            },
            created_at=now(),
            updated_at=now(),
        ))

    tree_resp = client.get(f"/api/media-studio/drafts/{draft['id']}/tree?modality=video&version={draft['version']}")
    assert tree_resp.status_code == 200, tree_resp.text
    cnode = next(n for n in tree_resp.json()["nodes"] if n["node_id"] == f"classic:{job_id}")
    assert cnode["classic_has_presenter_source"] is True
    assert cnode["classic_packaging_mode"] == "enhanced"
    assert "?v=" in cnode["demo_outputs"][0]["preview_url"]

    pkg_calls = []

    def _fake_local_pkg(**kwargs):
        pkg_calls.append(kwargs)
        out_dir = Path(kwargs["output_dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "video.mp4").write_bytes(b"REPACKAGED_CLASSIC_MP4")
        return {"packaging_metrics": {"packaging_mode": kwargs["packaging_mode"], "render_elapsed_sec": 1.2}}

    monkeypatch.setattr(presenter_pipeline, "run_local_presenter_package", _fake_local_pkg)

    repkg_resp = client.post(
        f"/api/media-studio/nodes/classic:{job_id}/repackage-presenter",
        json={
            "packaging_mode": "classic",
            "enable_keypoint_callouts": False,
            "enable_loudnorm_lufs16": False,
            "enable_contact_sheet_9": False,
            "accent_color": "#1d4ed8",
            "force_server_fallback": True,
        },
    )
    assert repkg_resp.status_code == 200, repkg_resp.text
    data = repkg_resp.json()
    assert data["ok"] is True
    assert len(pkg_calls) == 1
    assert pkg_calls[0]["packaging_mode"] == "classic"
    assert pkg_calls[0]["accent_color"] == "#1d4ed8"
    # Raw presenter-source.mp4 MUST remain untouched on disk for unlimited future 0-credit repackaging
    assert (work / "presenter-source.mp4").read_bytes() == raw_bytes
    assert (work / "video.mp4").read_bytes() == b"REPACKAGED_CLASSIC_MP4"
    assert data["node"]["classic_has_presenter_source"] is True
    assert data["node"]["classic_packaging_mode"] == "classic"
    assert data["node"]["classic_accent_color"] == "#1d4ed8"


def test_animation_transition_scheme_a_demo_zero_chanjing_and_cached_export(tmp_path, monkeypatch):
    """Strategy 2 (Scheme A):
    1) Animation + transition_person stays in Demo Tree (0 Chanjing calls during Demo);
    2) `_ensure_transition_presenter_source` persists `presenter-source.mp4` on first export and hits cache
       (0 Chanjing calls) on subsequent presets/branches with the same `tts_fp`;
    3) `GET /tree` surfaces `transition_source_cached=True` and `export-finals` enters async `preparing`."""
    import wave as _wave
    from fastapi.testclient import TestClient
    from backend.app.db import Record, User, now
    from backend.app.integrations import chanjing as cj_mod
    from backend.app.local_workshop import media_tree as mt_mod
    from backend.app.main import create_app

    app = create_app(tmp_path)
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).is_success
    with app.state.Session.begin() as db:
        sys_row = db.get(Record, "system-settings")
        sys_p = dict((sys_row.payload if sys_row else {}) or {})
        sys_p["framevideo"] = {
            "enabled": True,
            "app_id": "sys-tr-app",
            "secret_key_encrypted": app.state.secrets.encrypt("sys-tr-sec"),
            "audio_verified": True,
            "audio_verified_app_id": "sys-tr-app",
            "audio_common_count": 3,
        }
        if sys_row:
            sys_row.payload = sys_p
        else:
            db.add(Record(id="system-settings", kind="system-settings", payload=sys_p))

    team = client.post("/api/teams", json={"name": "动画转场方案A团队"}).json()
    ip = client.post("/api/ips", json={"name": "动画转场IP", "team_id": team["id"]}).json()
    draft = client.post(
        "/api/drafts",
        json={"ip_id": ip["id"], "title": "先小样再合成转场测试", "body": "先零成本确认动画小样，导出正片时再合成数字人转场并保留原片。"},
    ).json()
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={"version": draft["version"]}).is_success

    prep_started = []
    monkeypatch.setattr(mt_mod, "_start_async_timeline_node_prep", lambda *a, **k: prep_started.append(k))

    # 1) Create animation node with transition_person='public' -> MUST create native Demo Tree node (NOT classic:!)
    create_resp = client.post(
        f"/api/media-studio/drafts/{draft['id']}/nodes",
        json={
            "modality": "video",
            "draft_version": draft["version"],
            "skill_id": "copy-pixel-explainer",
            "style_overlay": {
                "variant": "arcade",
                "voice": "female",
                "transition_person": "public",
                "packaging_mode": "enhanced",
            },
            "force_server_fallback": True,
        },
    )
    assert create_resp.status_code == 200, create_resp.text
    node = create_resp.json()["node"]
    node_id = node["node_id"]
    assert not node_id.startswith("classic:"), "Scheme A animation+transition MUST stay in native Demo Tree!"
    assert node["style_overlay"]["transition_person"] == "public"
    assert len(prep_started) == 1

    # Simulate completed Demo with valid timeline_bundle + narration.wav
    bundle_jid = "ws-bundle-tr-001"
    tl_work = Path(app.state.data_dir) / "pixel-media" / bundle_jid
    tl_work.mkdir(parents=True, exist_ok=True)
    with _wave.open(str(tl_work / "narration.wav"), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 16000)  # 1.0s valid silent WAV
    with app.state.Session.begin() as db:
        nrow = db.get(Record, node_id)
        np = dict(nrow.payload or {})
        np["demo_status"] = "succeeded"
        np["timeline_bundle"] = {
            "bundle_job_id": bundle_jid,
            "engine": "pixel",
            "directed": True,
            "stage_fingerprints": {"tts": "tts-fp-stable-123"},
        }
        nrow.payload = np
        admin_id = db.query(User).filter(User.username == "admin").first().id

    # 2) Mock ChanjingClient & verify 1st call invokes Chanjing ONCE, 2nd call hits cache (0 Chanjing calls!)
    chanjing_calls = []

    class _FakeChanjingClient:
        def __init__(self, app_id, secret_key, *a, **k):
            self.app_id = app_id
            self.secret_key = secret_key

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def set_progress(self, *a, **k):
            pass

        def set_checkpoint(self, cb):
            self._cb = cb

        def _select_person(self, portrait=True, gender="male"):
            return {"id": "pub-1", "gender": gender}

        def upload_transition_audio(self, wav_path):
            return "cj-file-001"

        def video_for_audio(self, audio_arg, person, length, dest_path, personal=False, transition=True):
            chanjing_calls.append({"audio": audio_arg, "person": person, "transition": transition})
            if getattr(self, "_cb", None):
                self._cb({"video_task_id": "cj-task-999"})
            Path(dest_path).write_bytes(b"CHANJING_TRANSITION_RAW_MP4_" * 80)

    monkeypatch.setattr(cj_mod, "ChanjingClient", _FakeChanjingClient)

    res1 = mt_mod._ensure_transition_presenter_source(
        app,
        user_id=admin_id,
        tl_work=tl_work,
        draft_id=draft["id"],
        tts_fp="tts-fp-stable-123",
        style_overlay=node["style_overlay"],
    )
    assert res1["reused"] is False
    assert len(chanjing_calls) == 1
    assert (tl_work / "presenter-source.mp4").is_file()

    # Second call (e.g. another platform preset or refined animation branch with same tts_fp) -> 0 Chanjing calls!
    res2 = mt_mod._ensure_transition_presenter_source(
        app,
        user_id=admin_id,
        tl_work=tl_work,
        draft_id=draft["id"],
        tts_fp="tts-fp-stable-123",
        style_overlay=node["style_overlay"],
    )
    assert res2["reused"] is True
    assert res2["cache_key"] == res1["cache_key"]
    assert len(chanjing_calls) == 1  # Still 1 -> 0 extra Chanjing credits!

    # 3) Tree endpoint surfaces `transition_source_cached=True` dynamically
    tree_after = client.get(f"/api/media-studio/drafts/{draft['id']}/tree?modality=video&version={draft['version']}").json()
    matched = next(n for n in tree_after["nodes"] if n["node_id"] == node_id)
    assert matched["transition_source_cached"] is True

    # 4) Formal export enters async `preparing` with `transition_enabled=True` & `transition_reused_cache=True`
    tr_started = []
    monkeypatch.setattr(mt_mod, "_start_async_transition_final_export", lambda *a, **k: tr_started.append(k))
    video_preset_id = tree_after["presets"][0]["id"]
    exp_resp = client.post(
        f"/api/media-studio/nodes/{node_id}/export-finals",
        json={"preset_ids": [video_preset_id], "force_server_fallback": True},
    )
    assert exp_resp.status_code == 200, exp_resp.text
    exp0 = exp_resp.json()["exports"][0]
    assert exp0["status"] == "preparing"
    assert exp0["transition_enabled"] is True
    assert exp0["transition_reused_cache"] is True
    assert len(tr_started) == 1

    # 5) Optional direct parallel final mode (`direct_transition_final=True`): skips Demo and pre-creates parallel final export
    prep_started.clear()
    direct_resp = client.post(
        f"/api/media-studio/drafts/{draft['id']}/nodes",
        json={
            "modality": "video",
            "draft_version": draft["version"],
            "skill_id": "copy-pixel-explainer",
            "style_overlay": {
                "variant": "arcade",
                "voice": "female",
                "transition_person": "public",
                "direct_transition_final": True,
                "packaging_mode": "enhanced",
            },
            "force_server_fallback": True,
        },
    )
    assert direct_resp.status_code == 200, direct_resp.text
    direct_node = direct_resp.json()["node"]
    assert direct_node["style_overlay"]["direct_transition_final"] is True
    assert len(direct_node["final_exports"]) == 1
    assert direct_node["final_exports"][0]["direct_parallel_final"] is True
    assert direct_node["final_exports"][0]["transition_enabled"] is True
    assert direct_node["final_exports"][0]["status"] == "preparing"
    assert len(prep_started) == 1
    assert prep_started[0]["direct_transition_export"]["export_id"] == direct_node["final_exports"][0]["export_id"]


def test_media_tree_cancel_force_retry_and_stale_preparing_auto_recovery(tmp_path, monkeypatch):
    """Verify:
    1) Active/stuck `preparing` demo node can be cancelled via `/cancel-demo` and force-retried via `/retry-demo`;
    2) Active/stuck formal export can be cancelled via `/exports/{id}/cancel` and force-retried;
    3) Orphaned `preparing` demo node (older than grace period, no live prep thread) auto-converges to `failed` on tree read."""
    from datetime import datetime, timedelta, timezone
    from fastapi.testclient import TestClient
    from backend.app.db import Record, now
    from backend.app.local_workshop import media_tree as mt_mod
    from backend.app.main import create_app

    app = create_app(tmp_path)
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).is_success
    team = client.post("/api/teams", json={"name": "取消与强制重试测试团队"}).json()
    ip = client.post("/api/ips", json={"name": "取消测试IP", "team_id": team["id"]}).json()
    draft = client.post(
        "/api/drafts",
        json={"ip_id": ip["id"], "title": "卡住任务取消与重试测试", "body": "验证取消、强制重试与重启僵尸任务自动收敛。"},
    ).json()
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={"version": draft["version"]}).is_success

    prep_calls = []
    monkeypatch.setattr(mt_mod, "_start_async_timeline_node_prep", lambda *a, **k: prep_calls.append(k))
    tr_calls = []
    monkeypatch.setattr(mt_mod, "_start_async_transition_final_export", lambda *a, **k: tr_calls.append(k))

    # Create a preparing demo node
    res = client.post(
        f"/api/media-studio/drafts/{draft['id']}/nodes",
        json={
            "modality": "video",
            "draft_version": draft["version"],
            "skill_id": "copy-pixel-explainer",
            "style_overlay": {"variant": "arcade", "voice": "female"},
            "force_server_fallback": True,
        },
    )
    assert res.status_code == 200, res.text
    node_id = res.json()["node"]["node_id"]
    assert len(prep_calls) == 1

    # 1) Cancel active preparing demo node
    cancel_res = client.post(f"/api/media-studio/nodes/{node_id}/cancel-demo")
    assert cancel_res.status_code == 200, cancel_res.text
    assert cancel_res.json()["node"]["demo_status"] == "cancelled"

    # 2) Retry cancelled node -> restarts preparing
    retry_res = client.post(f"/api/media-studio/nodes/{node_id}/retry-demo", json={"force_cloud": True})
    assert retry_res.status_code == 200, retry_res.text
    assert retry_res.json()["node"]["demo_status"] == "preparing"
    assert len(prep_calls) == 2

    # 3) Force-retry while STILL preparing (1-click cancel + restart!)
    force_res = client.post(
        f"/api/media-studio/nodes/{node_id}/retry-demo",
        json={"force_cloud": True, "force_cancel_running": True},
    )
    assert force_res.status_code == 200, force_res.text
    assert force_res.json()["node"]["demo_status"] == "preparing"
    assert len(prep_calls) == 3

    # 4) Cancel & force-retry an active transition formal export
    exp_id = "exp-cancel-test-01"
    with app.state.Session.begin() as db:
        nrow = db.get(Record, node_id)
        np = dict(nrow.payload or {})
        np["demo_status"] = "succeeded"
        np["final_exports"] = [
            {
                "export_id": exp_id,
                "preset_id": "channels_landscape_1080p",
                "preset_label": "视频号横屏",
                "platform": "视频号",
                "render_spec": {"width": 1920, "height": 1080, "fps": 30},
                "transition_enabled": True,
                "execution_mode": "server_fallback",
                "job_id": "",
                "status": "preparing",
                "stage": "presenting",
                "percent": 35,
                "detail": "正在合成数字人转场…",
                "created_at": now(),
            }
        ]
        nrow.payload = np

    ce_res = client.post(f"/api/media-studio/nodes/{node_id}/exports/{exp_id}/cancel")
    assert ce_res.status_code == 200, ce_res.text
    assert ce_res.json()["export"]["status"] == "cancelled"

    re_res = client.post(
        f"/api/media-studio/nodes/{node_id}/exports/{exp_id}/retry",
        json={"force_cancel_running": True},
    )
    assert re_res.status_code == 200, re_res.text
    assert re_res.json()["export"]["status"] == "preparing"
    assert len(tr_calls) == 1

    # 5) Stale/orphaned `preparing` node (updated 5 min ago, no active thread) auto-converges to `failed`
    old_ts = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    with app.state.Session.begin() as db:
        nrow = db.get(Record, node_id)
        np = dict(nrow.payload or {})
        np["demo_status"] = "preparing"
        np["demo_stage"] = "preparing"
        np["demo_percent"] = 50
        np["updated_at"] = old_ts
        nrow.payload = np
        nrow.updated_at = old_ts

    tree_after = client.get(f"/api/media-studio/drafts/{draft['id']}/tree?modality=video&version={draft['version']}").json()
    matched = next(n for n in tree_after["nodes"] if n["node_id"] == node_id)
    assert matched["demo_status"] == "failed"
    assert "中断" in str(matched["demo_error"])







