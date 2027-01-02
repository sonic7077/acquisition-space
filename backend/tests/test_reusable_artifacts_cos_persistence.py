"""End-to-end tests for Unified Reusable AI/Media Artifact Persistence:
1. Structured AI text/script files stored in SQLite DB (`workshop_reusable_artifacts`);
2. ALL reusable binary files (including <2MB audio/bundles AND >2MB videos) archived to COS;
3. Total server local disk wipe -> automatic recovery (texts from DB, binaries from COS);
4. Agent `/internal/agents/assets/timeline_bundle__*` 302 COS fallback on disk-miss (even <2MB!)
   and legacy non-redirect transparent COS restore;
5. Classic digital-human repackage & animation transition reuse after server local disk wipe (0 Chanjing calls).
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import shutil
import wave

from fastapi.testclient import TestClient

from backend.app.db import AgentCommand, ExecutorNode, Record, User, now
from backend.app.local_workshop import media_tree as mt_mod
from backend.app.local_workshop import presenter_pipeline
from backend.app.local_workshop import reusable_artifacts as ra
from backend.app.main import create_app
from backend.app.pixel_media import KIND as PIXEL_JOB_KIND, job_root


class _InMemoryCosClient:
    """Minimal in-memory COS double matching S3CompatibleOssDemoStorage contract."""

    storage_mode = "oss"

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.put_calls: list[str] = []
        self.download_calls: list[str] = []

    def head_object(self, object_key: str, *, timeout: int = 12):
        raw = self.objects.get(object_key)
        if raw is None:
            return None
        return {"exists": True, "object_key": object_key, "size_bytes": len(raw)}

    def put_file(self, object_key: str, file_path: Path, *, content_type: str = "application/octet-stream", timeout: int = 240):
        raw = Path(file_path).read_bytes()
        self.objects[object_key] = raw
        self.put_calls.append(object_key)
        return {"object_key": object_key, "size_bytes": len(raw)}

    def put_object(self, object_key: str, data: bytes, *, content_type: str = "application/octet-stream", timeout: int = 120):
        self.objects[object_key] = bytes(data)
        self.put_calls.append(object_key)
        return {"object_key": object_key, "size_bytes": len(data)}

    def download_to_file(self, object_key: str, dest_path: Path, *, timeout: int = 180) -> bool:
        raw = self.objects.get(object_key)
        if raw is None:
            return False
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(raw)
        self.download_calls.append(object_key)
        return True

    def presign_get_url(self, object_key: str, *, expires_in: int = 1800, attachment_filename: str | None = None) -> str:
        return f"https://mock-bucket.cos.ap-beijing.myqcloud.com/{object_key}?sign=mock&exp={expires_in}"


def _wait_cos_threads(app) -> None:
    for th in list(getattr(app.state, "_reusable_cos_threads", None) or []):
        th.join(timeout=10.0)


def test_reusable_scope_db_texts_and_full_cos_archive_survive_disk_wipe(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    cos = _InMemoryCosClient()
    monkeypatch.setattr(ra, "get_workshop_cos_client", lambda _data_dir: cos)

    bundle_id = "ws-bundle-persist-01"
    work = Path(app.state.data_dir) / "pixel-media" / bundle_id
    work.mkdir(parents=True, exist_ok=True)
    captions_txt = '[[0.0, 2.5, "第一句字幕"], [2.5, 5.0, "第二句字幕"]]'
    plan_txt = '{"scenes": [{"id": "s1", "title": "核心观点"}]}'
    outline_txt = "# 保险规划\n- 养老金\n- 避坑指南\n"
    wav_bytes = b"RIFF_SMALL_WAV_UNDER_2MB_" * 400       # ~10 KB (<2MB)
    tar_bytes = b"TAR_GZ_SMALL_BUNDLE_UNDER_2MB_" * 1500  # ~45 KB (<2MB)

    (work / "captions.json").write_text(captions_txt, encoding="utf-8")
    (work / "flat_plan.json").write_text(plan_txt, encoding="utf-8")
    (work / "markmap_outline.md").write_text(outline_txt, encoding="utf-8")
    (work / "narration.wav").write_bytes(wav_bytes)
    (work / "timeline-bundle.tar.gz").write_bytes(tar_bytes)

    with app.state.Session.begin() as db:
        ra.record_reusable_scope(
            app,
            db,
            scope_kind="bundle",
            scope_id=bundle_id,
            work_dir=work,
            text_filenames=ra.BUNDLE_TEXT_FILENAMES,
            binary_filenames=ra.BUNDLE_BINARY_FILENAMES,
            engine="flat",
            stage_fingerprints={"tts": "fp-tts-1", "storyboard": "fp-sb-1"},
            async_cos=True,
        )
    _wait_cos_threads(app)

    # Verify DB record captured inline_texts AND async COS uploaded BOTH small (<2MB) binaries!
    with app.state.Session() as db:
        rec = ra.get_reusable_scope_record(db, "bundle", bundle_id)
        assert rec is not None
        assert rec["inline_texts"]["captions.json"] == captions_txt
        assert rec["inline_texts"]["flat_plan.json"] == plan_txt
        assert rec["inline_texts"]["markmap_outline.md"] == outline_txt
        assert rec["binary_files"]["narration.wav"]["cos_status"] == "uploaded"
        assert rec["binary_files"]["timeline-bundle.tar.gz"]["cos_status"] == "uploaded"
        assert len(cos.put_calls) == 2

    # Simulate COMPLETE server local disk wipe!
    shutil.rmtree(work)
    assert not work.exists()

    with app.state.Session() as db:
        restored = ra.restore_scope_files_from_store(
            app,
            db,
            scope_kind="bundle",
            scope_id=bundle_id,
            work_dir=work,
        )
    assert restored["captions.json"] == "db"
    assert restored["flat_plan.json"] == "db"
    assert restored["markmap_outline.md"] == "db"
    assert restored["narration.wav"] == "cos"
    assert restored["timeline-bundle.tar.gz"] == "cos"
    assert (work / "captions.json").read_text(encoding="utf-8") == captions_txt
    assert (work / "flat_plan.json").read_text(encoding="utf-8") == plan_txt
    assert (work / "markmap_outline.md").read_text(encoding="utf-8") == outline_txt
    assert (work / "narration.wav").read_bytes() == wav_bytes
    assert (work / "timeline-bundle.tar.gz").read_bytes() == tar_bytes


def test_agent_download_timeline_bundle_recovers_from_cos_when_server_disk_missing(tmp_path, monkeypatch):
    from backend.app.operations import agent_routes as ar_mod

    app = create_app(tmp_path)
    cos = _InMemoryCosClient()
    monkeypatch.setattr(ra, "get_workshop_cos_client", lambda _data_dir: cos)
    monkeypatch.setattr(ar_mod, "get_workshop_cos_client", lambda _data_dir: cos)

    client = TestClient(app)
    pm_id = "ws-dl-miss-01"
    work = Path(app.state.data_dir) / "pixel-media" / pm_id
    work.mkdir(parents=True, exist_ok=True)
    small_audio = b"SMALL_M4A_AUDIO_12KB_" * 600  # ~12.6 KB (<2MB)
    small_sha = hashlib.sha256(small_audio).hexdigest()
    (work / "narration.m4a").write_bytes(small_audio)

    raw_secret = "agent-secret-reusable-test"
    secret_hash = hashlib.sha256(raw_secret.encode()).hexdigest()
    action_id = "act-dl-cos-01"
    asset_id = f"timeline_bundle__{pm_id}__narration.m4a"

    with app.state.Session.begin() as db:
        admin = db.query(User).filter(User.username == "admin").first()
        ra.record_reusable_scope(
            app,
            db,
            scope_kind="bundle",
            scope_id=pm_id,
            work_dir=work,
            binary_filenames=("narration.m4a",),
            async_cos=False,
        )
        node = ExecutorNode(
            id="node-cos-test-1",
            owner_user_id=admin.id,
            name="Test Mac",
            machine_id="mach-cos-1",
            secret_hash=secret_hash,
            status="online",
            node_scope="client_local",
            transport_mode="long_poll",
            created_at=now(),
            updated_at=now(),
        )
        db.add(node)
        db.add(AgentCommand(
            id="cmd-cos-1",
            action_id=action_id,
            node_id=node.id,
            tool_name="workshop.run_plan",
            status="leased",
            arguments_json={},
            media_refs_json=[{"asset_id": asset_id, "filename": "narration.m4a", "sha256": small_sha}],
            created_at=now(),
            updated_at=now(),
        ))

    # Wipe the small file from server local disk completely!
    (work / "narration.m4a").unlink()
    assert not (work / "narration.m4a").is_file()

    headers_redirect = {
        "Authorization": f"Bearer {raw_secret}",
        "X-Supports-Oss-Redirect": "1",
    }
    resp_302 = client.get(
        f"/internal/agents/assets/{asset_id}",
        params={"action_id": action_id},
        headers=headers_redirect,
        follow_redirects=False,
    )
    assert resp_302.status_code == 302, resp_302.text
    assert resp_302.headers.get("X-Recovered-From") == "cos_index"
    assert "mock-bucket.cos.ap-beijing.myqcloud.com" in resp_302.headers["location"]
    # File was NOT even pulled back to server disk for redirect-capable thick client!
    assert not (work / "narration.m4a").is_file()

    # Legacy agent without X-Supports-Oss-Redirect -> server transparently restores from COS and streams 200!
    resp_200 = client.get(
        f"/internal/agents/assets/{asset_id}",
        params={"action_id": action_id},
        headers={"Authorization": f"Bearer {raw_secret}"},
    )
    assert resp_200.status_code == 200, resp_200.text
    assert resp_200.content == small_audio
    assert (work / "narration.m4a").is_file()


def test_classic_repackage_and_transition_reuse_after_server_disk_wipe(tmp_path, monkeypatch):
    app = create_app(tmp_path)
    cos = _InMemoryCosClient()
    monkeypatch.setattr(ra, "get_workshop_cos_client", lambda _data_dir: cos)

    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).is_success
    team = client.post("/api/teams", json={"name": "缺盘回源测试团队"}).json()
    ip = client.post("/api/ips", json={"name": "缺盘回源IP", "team_id": team["id"]}).json()
    draft = client.post(
        "/api/drafts",
        json={"ip_id": ip["id"], "title": "服务器清盘后COS回源验证", "body": "清盘后依然能零蝉镜重包装和复用转场原片。"},
    ).json()
    assert client.post(f"/api/drafts/{draft['id']}/approve", json={"version": draft["version"]}).is_success

    # 1) Classic framevideo job: archive presenter-source.mp4 to COS, then DELETE local presenter-source.mp4!
    job_id = "pm-fv-wipe-01"
    work = job_root(app, job_id)
    work.mkdir(parents=True, exist_ok=True)
    raw_presenter = b"RAW_PRESENTER_VIDEO_IN_COS_" * 80
    (work / "presenter-source.mp4").write_bytes(raw_presenter)
    (work / "video.mp4").write_bytes(b"PACKAGED_VIDEO_V1")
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
        ra.record_reusable_scope(
            app,
            db,
            scope_kind="classic_presenter",
            scope_id=job_id,
            work_dir=work,
            text_filenames=ra.CLASSIC_PRESENTER_TEXT_FILENAMES,
            binary_filenames=ra.CLASSIC_PRESENTER_BINARY_FILENAMES,
            draft_id=draft["id"],
            engine="framevideo",
            async_cos=False,
        )
    # Delete local presenter-source.mp4!
    (work / "presenter-source.mp4").unlink()
    assert not (work / "presenter-source.mp4").is_file()

    # Demo tree STILL reports classic_has_presenter_source=True via DB+COS index!
    tree_res = client.get(f"/api/media-studio/drafts/{draft['id']}/tree?modality=video&version={draft['version']}").json()
    cnode = next(n for n in tree_res["nodes"] if n["node_id"] == f"classic:{job_id}")
    assert cnode["classic_has_presenter_source"] is True

    def _fake_local_pkg(**kwargs):
        # Verify presenter-source.mp4 was transparently restored from COS before packaging!
        assert Path(kwargs["input_file"]).read_bytes() == raw_presenter
        out_dir = Path(kwargs["output_dir"])
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "video.mp4").write_bytes(b"REPACKAGED_AFTER_COS_RESTORE")
        return {"packaging_metrics": {"packaging_mode": kwargs["packaging_mode"], "render_elapsed_sec": 0.9}}

    monkeypatch.setattr(presenter_pipeline, "run_local_presenter_package", _fake_local_pkg)

    repkg = client.post(
        f"/api/media-studio/nodes/classic:{job_id}/repackage-presenter",
        json={"packaging_mode": "classic", "force_server_fallback": True},
    )
    assert repkg.status_code == 200, repkg.text
    assert (work / "presenter-source.mp4").read_bytes() == raw_presenter
    assert (work / "video.mp4").read_bytes() == b"REPACKAGED_AFTER_COS_RESTORE"

    # 2) Transition cache: archive presenter-source.mp4 to COS, wipe local cache dir -> 0 Chanjing calls on reuse!
    overlay = {"transition_person": "public", "voice": "female"}
    cache_key = mt_mod._compute_transition_cache_key(draft["id"], "tts-fp-cos-wipe", overlay)
    cache_dir = mt_mod._transition_cache_dir(app.state.data_dir, cache_key)
    cache_dir.mkdir(parents=True, exist_ok=True)
    tr_bytes = b"TRANSITION_PRESENTER_COS_BACKUP_" * 80
    (cache_dir / "presenter-source.mp4").write_bytes(tr_bytes)
    (cache_dir / "meta.json").write_text('{"video_task_id":"cj-cos-1"}', encoding="utf-8")
    with app.state.Session.begin() as db:
        admin_id = db.query(User).filter(User.username == "admin").first().id
        ra.record_reusable_scope(
            app,
            db,
            scope_kind="transition",
            scope_id=cache_key,
            work_dir=cache_dir,
            text_filenames=ra.TRANSITION_TEXT_FILENAMES,
            binary_filenames=ra.TRANSITION_BINARY_FILENAMES,
            draft_id=draft["id"],
            engine="transition",
            async_cos=False,
        )
    # Wipe entire local transition cache dir!
    shutil.rmtree(cache_dir)
    assert not cache_dir.exists()

    tl_work = Path(app.state.data_dir) / "pixel-media" / "ws-tr-cos-reuse"
    tl_work.mkdir(parents=True, exist_ok=True)
    res = mt_mod._ensure_transition_presenter_source(
        app,
        user_id=admin_id,
        tl_work=tl_work,
        draft_id=draft["id"],
        tts_fp="tts-fp-cos-wipe",
        style_overlay=overlay,
    )
    assert res["reused"] is True
    assert (tl_work / "presenter-source.mp4").read_bytes() == tr_bytes
    assert res["meta"]["video_task_id"] == "cj-cos-1"
