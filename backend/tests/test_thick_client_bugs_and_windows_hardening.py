"""Regression tests for the 9 thick-client live bugs, unified queue, CDP guard, and Windows upgrade hardening."""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import inspect
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import wave

from fastapi.testclient import TestClient
import pytest

from backend.app.db import AgentCommand, ExecutorNode, Record, User, now
from backend.app.local_workshop.service import get_user_local_queue
from backend.app.local_workshop.timeline_bundler import prepare_workshop_timeline_inputs
from backend.app.main import create_app


REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_dummy_wav(path: Path, dur_sec: float = 1.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * int(16000 * dur_sec))


# ---------------------------------------------------------------------------
# Bug #1: Timeline bundler voice resolution (personal voice & system fallback)
# ---------------------------------------------------------------------------


def test_timeline_bundler_falls_back_to_default_system_voice_when_no_cloned_voice(tmp_path: Path, monkeypatch):
    from backend.app import minimax_voice, pixel_media
    from backend.app.integrations import minimax_tts

    captured_spec: dict[str, Any] = {}

    def fake_ready(_cfg, _secrets):
        return True

    def fake_resolve_cfg(_db, _uid, _scope, _secrets):
        return {"api_key_encrypted": "enc", "enabled": True}

    def fake_generate(work, spec, _cfg, _secrets, _stage=None):
        captured_spec.update(spec)
        _make_dummy_wav(work / "narration.wav", 1.2)
        (work / "captions.json").write_text(json.dumps([[0.0, 1.2, "测试字幕"]]), encoding="utf-8")
        return 1.2

    def fake_direct(_app, work, _spec, _cb=None):
        (work / "storyboard.json").write_text(json.dumps({"scenes": []}), encoding="utf-8")

    def fake_bundle(_scheme, _work, _spec, node_info=None):
        return {"bundle_path": str(tmp_path / "b.tar.gz"), "duration_sec": 1.2}

    monkeypatch.setattr(minimax_tts, "minimax_ready", fake_ready)
    monkeypatch.setattr(minimax_voice, "resolve_job_minimax_config", fake_resolve_cfg)
    monkeypatch.setattr(minimax_voice, "default_user_voice", lambda _db, _u: None)
    monkeypatch.setattr(pixel_media, "require_video_director", lambda _app, _spec: None)
    monkeypatch.setattr(pixel_media, "generate_minimax_narration", fake_generate)
    monkeypatch.setattr(pixel_media, "direct_video_inputs", fake_direct)
    monkeypatch.setattr(
        "backend.app.local_workshop.timeline_bundler.prepare_timeline_bundle",
        fake_bundle,
    )

    fake_app = SimpleNamespace(state=SimpleNamespace(secrets=object()))
    res = prepare_workshop_timeline_inputs(
        fake_app,
        None,
        "u-no-voice",
        tmp_path / "work1",
        scheme="lanshu",
        title="测试标题",
        source_text="测试口播正文内容。",
        options={},
    )
    assert res["duration_sec"] == 1.2
    assert captured_spec["minimax_voice_id"] == minimax_tts.default_system_voice("female")


def test_timeline_bundler_prefers_user_default_cloned_voice(tmp_path: Path, monkeypatch):
    from backend.app import minimax_voice, pixel_media
    from backend.app.integrations import minimax_tts

    captured_spec: dict[str, Any] = {}
    captured_scopes: list[str] = []

    monkeypatch.setattr(minimax_tts, "minimax_ready", lambda _cfg, _sec: True)

    def fake_resolve_cfg(_db, _uid, scope, _sec):
        captured_scopes.append(scope)
        return {"api_key_encrypted": "enc", "enabled": True}

    monkeypatch.setattr(minimax_voice, "resolve_job_minimax_config", fake_resolve_cfg)
    monkeypatch.setattr(
        minimax_voice,
        "default_user_voice",
        lambda _db, _u: {"voice_id": "cloned-voice-888", "credential_scope": "personal"},
    )
    monkeypatch.setattr(pixel_media, "require_video_director", lambda _app, _spec: None)

    def fake_generate(work, spec, _cfg, _secrets, _stage=None):
        captured_spec.update(spec)
        _make_dummy_wav(work / "narration.wav", 1.0)
        (work / "captions.json").write_text(json.dumps([[0.0, 1.0, "克隆音色测试"]]), encoding="utf-8")
        return 1.0

    monkeypatch.setattr(pixel_media, "generate_minimax_narration", fake_generate)
    monkeypatch.setattr(pixel_media, "direct_video_inputs", lambda _a, _w, _s, _cb=None: None)
    monkeypatch.setattr(
        "backend.app.local_workshop.timeline_bundler.prepare_timeline_bundle",
        lambda _sc, _w, _sp, node_info=None: {"duration_sec": 1.0},
    )

    class _FakeDb:
        def get(self, _model, uid):
            return SimpleNamespace(id=uid, role="member")

    fake_app = SimpleNamespace(state=SimpleNamespace(secrets=object()))
    prepare_workshop_timeline_inputs(
        fake_app,
        _FakeDb(),
        "u-cloned",
        tmp_path / "work2",
        scheme="flat",
        title="个人音色测试",
        source_text="正文",
        options={},
    )
    assert captured_spec["minimax_voice_id"] == "cloned-voice-888"
    assert "personal" in captured_scopes


# ---------------------------------------------------------------------------
# Bug #2: vcat_agent cloud_upload uses _srv_headers (zero _auth_headers left)
# ---------------------------------------------------------------------------


def test_vcat_agent_upload_uses_srv_headers_and_no_auth_headers_remains(tmp_path: Path):
    from executor import vcat_agent

    src = (REPO_ROOT / "executor" / "vcat_agent.py").read_text(encoding="utf-8")
    assert "_auth_headers" not in src

    sample_mp4 = tmp_path / "final.mp4"
    sample_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 256)

    captured: dict[str, Any] = {}

    class _FakeResp:
        status_code = 200
        headers = {"content-type": "application/json"}

        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True, "artifact": "video"}

    class _FakeClient:
        def put(self, url, *, content=None, headers=None, timeout=None):
            captured["url"] = url
            captured["headers"] = dict(headers or {})
            captured["size"] = len(content or b"")
            return _FakeResp()

    runner = vcat_agent.VcatAgentRunner(
        server_url="https://example.local",
        mcp_url="http://127.0.0.1:3199/mcp",
        mcp_token="tok",
        state_dir=tmp_path / "state",
    )
    runner.node_id = "node-1"
    runner.node_secret = "secret-xyz"
    runner._server_client = _FakeClient()
    runner._report_progress = lambda *a, **kw: None  # type: ignore

    res = runner._upload_workshop_artifacts(
        "pm-timeline-job1-abc",
        {"outputs": [{"role": "video", "modality": "video", "local_path": str(sample_mp4), "mime_type": "video/mp4"}]},
        {
            "enabled": True,
            "targets": {
                "video": {
                    "server_path": "/internal/agents/pixel-media/job1/artifact/video",
                    "content_type": "video/mp4",
                }
            },
        },
    )
    assert res["video"]["ok"] is True
    assert captured["url"] == "/internal/agents/pixel-media/job1/artifact/video"
    assert captured["headers"]["Authorization"] == "Bearer secret-xyz"
    assert captured["headers"]["X-Action-Id"] == "pm-timeline-job1-abc"
    assert len(captured["headers"]["X-File-Sha256"]) == 64


# ---------------------------------------------------------------------------
# Bug #3 & #9: Unified Local Queue multi-source merge, timing, cancel & node delete
# ---------------------------------------------------------------------------


def test_unified_local_queue_merges_workshop_preparing_pixel_media_and_supports_cancel(tmp_path: Path):
    app = create_app(data_dir=tmp_path / "data")
    with app.state.Session() as db:
        u = User(
            id="u-q-1",
            username="tester_q",
            name="测试员",
            role="member",
            password_hash="x",
        )
        db.add(u)
        node = ExecutorNode(
            id="node-q-1",
            name="TesterMac",
            owner_user_id=u.id,
            transport_mode="agent_relay",
            node_scope="client_local",
            status="online",
            secret_hash="h",
            created_at=now(),
            updated_at=now(),
        )
        db.add(node)

        t0 = (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat()
        t1 = (datetime.now(timezone.utc) - timedelta(seconds=40)).isoformat()

        # 1) Completed workshop demo job
        db.add(
            Record(
                id="ws-demo-1",
                kind="workshop_jobs",
                owner_id=u.id,
                created_at=t0,
                updated_at=t1,
                payload={
                    "job_id": "ws-demo-1",
                    "created_by": u.id,
                    "title": "小样测试",
                    "skill_id": "workshop-social-card-local",
                    "skill_name": "图文卡片",
                    "node_id": node.id,
                    "status": "succeeded",
                    "render_tier": "demo",
                    "percent": 100,
                    "created_at": t0,
                    "started_at": t0,
                    "finished_at": t1,
                },
            )
        )

        # 2) Preparing media tree node (not yet in workshop_jobs)
        db.add(
            Record(
                id="mnode-prep-1",
                kind="draft_media_tree_nodes",
                owner_id=u.id,
                created_at=t1,
                updated_at=now(),
                payload={
                    "node_id": "mnode-prep-1",
                    "draft_id": "draft-1",
                    "draft_title": "重疾险科普",
                    "version_label": "v0",
                    "modality": "video",
                    "demo_status": "preparing",
                    "demo_percent": 32,
                    "demo_stage_label": "云端正在合成口播配音…",
                },
            )
        )

        # 3) Running classic pixel_media 1080p job dispatched to thick client
        cmd = AgentCommand(
            id="cmd-pm-1",
            node_id=node.id,
            action_id="pm-timeline-pmjob1-123456",
            tool_name="skill_plan_run",
            lane="skill_exec",
            status="leased",
            arguments_json={"job_id": "pmjob1"},
            progress_json={"percent": 50, "message": "本机渲染 600/1200 帧（12.0 fps · 预计剩余 50s）", "updated_at": now()},
            created_at=t1,
            updated_at=now(),
        )
        db.add(cmd)
        db.add(
            Record(
                id="pmjob1",
                kind="pixel_media_jobs",
                owner_id=u.id,
                created_at=t1,
                updated_at=now(),
                payload={
                    "id": "pmjob1",
                    "requested_by": u.id,
                    "draft_id": "draft-2",
                    "title": "蓝书1080p正片",
                    "scheme": "lanshu",
                    "status": "running",
                    "progress": 65,
                    "render_node_name": "TesterMac",
                },
            )
        )
        db.commit()

        q = get_user_local_queue(db, u, limit=50)
        assert q["summary"]["active_total"] == 2
        assert q["summary"]["running_count"] == 2
        assert q["summary"]["preparing_count"] == 1
        assert q["summary"]["completed_count"] == 1
        assert q["summary"]["demo_count"] == 2
        assert q["summary"]["final_count"] == 1

        by_id = {item["job_id"]: item for item in [*q["running"], *q["queued"], *q["recent_done"]]}
        assert "ws-demo-1" in by_id
        assert "tree:mnode-prep-1" in by_id
        assert "pm:pmjob1" in by_id

        # Completed item MUST expose started_at, finished_at, elapsed_sec
        done_item = by_id["ws-demo-1"]
        assert done_item["started_at"] == t0
        assert done_item["finished_at"] == t1
        assert done_item["elapsed_sec"] == 80
        assert done_item["estimated_finish_at"] is None

        # Running pixel_media item MUST have finished_at=None and estimated_finish_at set
        pm_item = by_id["pm:pmjob1"]
        assert pm_item["render_tier"] == "final"
        assert pm_item["finished_at"] is None
        assert pm_item["started_at"] is not None
        assert pm_item["estimated_finish_at"] is not None
        assert pm_item["can_cancel"] is True


# ---------------------------------------------------------------------------
# Bug #4: Windows pystray 2-arg contract, --smoke-test, CI & installer checks, watchdog rollback
# ---------------------------------------------------------------------------


def test_desktop_app_pystray_menu_callbacks_max_2_args_and_smoke_test(tmp_path: Path):
    from executor import desktop_app

    # 1. Static AST check: no lambda with >2 positional args inside desktop_app.py
    src = (REPO_ROOT / "executor" / "desktop_app.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn_name = ""
            if isinstance(node.func, ast.Attribute):
                fn_name = node.func.attr
            elif isinstance(node.func, ast.Name):
                fn_name = node.func.id
            if fn_name == "MenuItem" and len(node.args) >= 2 and isinstance(node.args[1], ast.Lambda):
                lam = node.args[1]
                total_args = len(lam.args.posonlyargs) + len(lam.args.args)
                assert total_args <= 2, f"pystray.MenuItem lambda at line {node.lineno} has {total_args} args (>2 crashes Windows pystray)"

    # 2. Runtime check of _make_open_profile_logs_handler arity
    h = desktop_app._make_open_profile_logs_handler(tmp_path / "logs")
    sig = inspect.signature(h)
    assert len(sig.parameters) == 2

    # 3. End-to-end run_smoke_test (real paired profile + gateway /health + pystray menu check)
    report_file = tmp_path / "smoke.json"
    rc = desktop_app.run_smoke_test(report_path=str(report_file))
    report = json.loads(report_file.read_text(encoding="utf-8"))
    if rc != 0 and "No module named 'pystray'" in str(report.get("error") or ""):
        # Dev backend venv may not install pystray; verify modules & gateway passed
        assert report["checks"].get("modules") is True
        assert report["checks"].get("gateway_health") is True
    else:
        assert rc == 0, f"desktop_app smoke test failed: {report}"
        assert report["ok"] is True
        assert report["checks"]["pystray_menu"] is True


def test_windows_packaging_ci_and_installer_hardening_guards():
    build_win = (REPO_ROOT / "executor" / "packaging" / "build_windows.ps1").read_text(encoding="utf-8")
    assert "--smoke-test" in build_win
    assert "smoke_report.json" in build_win

    workflow = (REPO_ROOT / ".github" / "workflows" / "build-agent-installers.yml").read_text(encoding="utf-8")
    assert workflow.count("executor/shell_supervisor.py") >= 2

    iss = (REPO_ROOT / "executor" / "packaging" / "installer.iss").read_text(encoding="utf-8")
    assert "IsAppDirLocked" in iss
    assert "python3*.dll" in iss
    assert "TryMoveAsideLockedInstall" in iss

    cleanup = (REPO_ROOT / "executor" / "packaging" / "cleanup_legacy.ps1").read_text(encoding="utf-8")
    assert "_old_*" in cleanup


def test_shell_supervisor_crash_loop_circuit_breaker_rolls_back(tmp_path: Path):
    from executor import shell_supervisor

    sup = shell_supervisor.ShellSupervisor(
        root_dir=tmp_path / "state",
        gateway_port=0,
        use_subprocess_workers=False,
    )
    bad_key = "3.9.9-deadbeef1234"
    # First crash within window -> restart only
    assert sup._record_worker_crash_and_should_rollback(bad_key, window_sec=45.0, threshold=2) is False
    # Second crash within window -> circuit-breaker trips rollback
    assert sup._record_worker_crash_and_should_rollback(bad_key, window_sec=45.0, threshold=2) is True
    assert bad_key in sup._blocked_runtimes
    # Bundled runtime never trips rollback
    assert sup._record_worker_crash_and_should_rollback(sup.runtime_mgr.bundled_runtime_key) is False


# ---------------------------------------------------------------------------
# Bug #9: CDP eval_value return_value=False & auto-recovery on reference chain error
# ---------------------------------------------------------------------------


def test_cdp_eval_value_return_value_false_and_reference_chain_recovery():
    from executor.skill_runtime import _MinimalCDPClient

    calls: list[dict[str, Any]] = []

    client = object.__new__(_MinimalCDPClient)

    def fake_call(method: str, params: dict[str, Any] | None = None, *, timeout: float = 60.0):
        calls.append({"method": method, "params": dict(params or {})})
        if params and params.get("returnByValue") and "return_obj" in str(params.get("expression")):
            raise RuntimeError("CDP 错误 (Runtime.evaluate): Object reference chain is too long")
        return {"result": {"value": True}}

    client.call = fake_call  # type: ignore

    # 1. Explicit return_value=False never requests returnByValue
    assert client.eval_value("window.renderAt(1.0)", await_promise=False, return_value=False) is None
    assert calls[-1]["params"]["returnByValue"] is False

    # 2. Automatic recovery when returnByValue=True hits Object reference chain is too long
    calls.clear()
    client.eval_value("return_obj()", await_promise=False, return_value=True)
    assert len(calls) == 2
    assert calls[0]["params"]["returnByValue"] is True
    assert calls[1]["params"]["returnByValue"] is False
