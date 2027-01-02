"""Regression tests for thick-client asset download resilience, >2MB timeline_bundle COS 302
acceleration, local SHA-256 reuse (anti-loopback), and skill_plan_run keepalive progress fidelity.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import time
from typing import Any

from fastapi.testclient import TestClient
import httpx

from backend.app.db import AgentCommand, ExecutorNode, now
from backend.app.main import create_app
from backend.app.operations import agent_routes
from executor import skill_runtime as sr
from executor.vcat_agent import VcatAgentRunner


def _make_paired_app_and_node(tmp_path: Path):
    app = create_app(data_dir=tmp_path / "data")
    client = TestClient(app)
    node_id = "node_test_dl_01"
    node_secret = "sec_test_dl_secret_01"
    with app.state.Session() as db:
        db.add(
            ExecutorNode(
                id=node_id,
                name="测试厚客户端",
                node_scope="client_local",
                transport_mode="agent_relay",
                owner_user_id="user_admin",
                secret_hash=hashlib.sha256(node_secret.encode("utf-8")).hexdigest(),
                status="online",
                last_heartbeat_at=now(),
                capabilities_json={"supports_local_workshop": True},
                created_at=now(),
                updated_at=now(),
            )
        )
        db.commit()
    return app, client, node_id, node_secret


def _seed_timeline_cmd(app, node_id: str, action_id: str, pm_id: str, bname: str, data: bytes) -> str:
    pm_dir = app.state.data_dir / "pixel-media" / pm_id
    pm_dir.mkdir(parents=True, exist_ok=True)
    (pm_dir / bname).write_bytes(data)
    sha = hashlib.sha256(data).hexdigest()
    asset_id = f"timeline_bundle__{pm_id}__{bname}"
    with app.state.Session() as db:
        db.add(
            AgentCommand(
                id=f"cmd_{action_id}",
                action_id=action_id,
                node_id=node_id,
                tool_name="skill_plan_run",
                status="leased",
                lane="skill_exec",
                arguments_json={"job_id": pm_id},
                media_refs_json=[
                    {
                        "asset_id": asset_id,
                        "filename": bname,
                        "sha256": sha,
                        "size_bytes": len(data),
                        "bytes": len(data),
                    }
                ],
                created_at=now(),
                updated_at=now(),
            )
        )
        db.commit()
    return asset_id


def test_timeline_bundle_cos_redirect_over_2mb_dedup_and_fallback(tmp_path: Path, monkeypatch):
    app, client, node_id, node_secret = _make_paired_app_and_node(tmp_path)
    agent_routes._TIMELINE_COS_UPLOADED_KEYS.clear()
    agent_routes._TIMELINE_COS_KEY_LOCKS.clear()

    small_bytes = b"S" * (2 * 1024 * 1024)  # exactly 2MB -> NOT > 2MB, stays local
    big_bytes = b"B" * (2 * 1024 * 1024 + 17)  # > 2MB -> COS 302

    small_asset = _seed_timeline_cmd(app, node_id, "act_small", "pm_small_01", "narration.wav", small_bytes)
    big_asset = _seed_timeline_cmd(app, node_id, "act_big", "pm_big_01", "presenter-source.mp4", big_bytes)

    class _FakeCos:
        def __init__(self) -> None:
            self.objects: dict[str, bytes] = {}
            self.put_calls: list[str] = []
            self.fail_put = False

        def head_object(self, key: str, *, timeout: int = 12):
            if key in self.objects:
                return {"exists": True, "size_bytes": len(self.objects[key])}
            return None

        def put_file(self, key: str, file_path: Path, *, content_type: str = "", timeout: int = 240):
            self.put_calls.append(key)
            if self.fail_put:
                raise RuntimeError("cos boom")
            self.objects[key] = Path(file_path).read_bytes()
            return {"object_key": key, "size_bytes": len(self.objects[key])}

        def presign_get_url(self, key: str, *, expires_in: int = 1800, attachment_filename: str | None = None) -> str:
            return f"https://cdn.example.com/{key}?sign=ok&fn={attachment_filename or ''}"

    fake_cos = _FakeCos()
    monkeypatch.setattr(agent_routes, "get_workshop_cos_client", lambda *_a, **_kw: fake_cos)

    headers = {"Authorization": f"Bearer {node_secret}", "X-Supports-Oss-Redirect": "1"}

    # 1) <= 2MB stays local 200 without touching COS
    r_small = client.get(
        f"/internal/agents/assets/{small_asset}",
        params={"action_id": "act_small"},
        headers=headers,
        follow_redirects=False,
    )
    assert r_small.status_code == 200
    assert len(r_small.content) == len(small_bytes)
    assert fake_cos.put_calls == []

    # 2) > 2MB with redirect support uploads once and returns 302 to COS presigned URL
    r_big1 = client.get(
        f"/internal/agents/assets/{big_asset}",
        params={"action_id": "act_big"},
        headers=headers,
        follow_redirects=False,
    )
    assert r_big1.status_code == 302
    assert r_big1.headers["x-storage-mode"] == "oss"
    assert r_big1.headers["x-cos-object-key"].startswith("workshop-timeline-bundles/pm_big_01/")
    assert r_big1.headers["location"].startswith("https://cdn.example.com/workshop-timeline-bundles/pm_big_01/")
    assert len(fake_cos.put_calls) == 1

    # 3) Second request for same file reuses cached/uploaded COS object without re-uploading
    r_big2 = client.get(
        f"/internal/agents/assets/{big_asset}",
        params={"action_id": "act_big"},
        headers=headers,
        follow_redirects=False,
    )
    assert r_big2.status_code == 302
    assert len(fake_cos.put_calls) == 1

    # 4) Without X-Supports-Oss-Redirect header, serves local 200 + supports HTTP Range 206
    r_no_redir = client.get(
        f"/internal/agents/assets/{big_asset}",
        params={"action_id": "act_big"},
        headers={"Authorization": f"Bearer {node_secret}", "Range": "bytes=0-1023"},
        follow_redirects=False,
    )
    assert r_no_redir.status_code == 206
    assert len(r_no_redir.content) == 1024
    assert r_no_redir.headers["content-range"].startswith("bytes 0-1023/")

    # 5) COS upload failure falls back cleanly to local FileResponse 200
    agent_routes._TIMELINE_COS_UPLOADED_KEYS.clear()
    fake_cos.objects.clear()
    fake_cos.fail_put = True
    r_fallback = client.get(
        f"/internal/agents/assets/{big_asset}",
        params={"action_id": "act_big"},
        headers=headers,
        follow_redirects=False,
    )
    assert r_fallback.status_code == 200
    assert len(r_fallback.content) == len(big_bytes)


def test_stream_download_asset_retries_with_range_resume_on_timeout_and_short_read(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VCAT_ASSET_DOWNLOAD_RETRIES", "4")
    monkeypatch.setenv("VCAT_ASSET_DOWNLOAD_RETRY_BACKOFF", "0")

    payload = (b"0123456789abcdef" * 4096) + b"TAIL-END!"
    total_len = len(payload)
    sha = hashlib.sha256(payload).hexdigest()

    seen_ranges: list[str | None] = []
    attempt_counter = {"n": 0}

    class _FlakyStream(httpx.SyncByteStream):
        def __init__(self, chunks: list[bytes], fail_exc: Exception | None = None) -> None:
            self._chunks = chunks
            self._fail_exc = fail_exc

        def __iter__(self):
            for ch in self._chunks:
                yield ch
            if self._fail_exc is not None:
                raise self._fail_exc

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/progress"):
            return httpx.Response(200, json={"ok": True})
        if request.url.path.startswith("/internal/agents/assets/"):
            attempt_counter["n"] += 1
            rng = request.headers.get("range")
            seen_ranges.append(rng)
            if attempt_counter["n"] == 1:
                # Attempt 1: send first 20000 bytes, then simulate TCP read timeout
                return httpx.Response(
                    200,
                    headers={"Content-Length": str(total_len)},
                    stream=_FlakyStream([payload[:20000]], httpx.ReadTimeout("The read operation timed out")),
                )
            if attempt_counter["n"] == 2:
                # Attempt 2: Range resume from 20000, send next 25000 bytes, then premature EOF (short read)
                assert rng == "bytes=20000-"
                return httpx.Response(
                    206,
                    headers={
                        "Content-Length": str(total_len - 20000),
                        "Content-Range": f"bytes 20000-{total_len - 1}/{total_len}",
                    },
                    stream=_FlakyStream([payload[20000:45000]], None),
                )
            # Attempt 3: Range resume from 45000 to EOF
            assert rng == "bytes=45000-"
            return httpx.Response(
                206,
                headers={
                    "Content-Length": str(total_len - 45000),
                    "Content-Range": f"bytes 45000-{total_len - 1}/{total_len}",
                },
                stream=_FlakyStream([payload[45000:]], None),
            )
        return httpx.Response(404)

    runner = VcatAgentRunner(
        server_url="http://127.0.0.1:8787",
        mcp_url="http://127.0.0.1:3199/mcp",
        mcp_token="",
        state_dir=tmp_path / "agent_state",
        server_http_client=httpx.Client(base_url="http://127.0.0.1:8787", transport=httpx.MockTransport(_handler)),
        mcp_http_client=httpx.Client(),
    )

    out_path = runner._stream_download_asset(
        "act_resume_01",
        {
            "asset_id": "timeline_bundle__pm01__presenter-source.mp4",
            "filename": "presenter-source.mp4",
            "sha256": sha,
            "bytes": total_len,
        },
    )
    assert attempt_counter["n"] == 3
    assert seen_ranges == [None, "bytes=20000-", "bytes=45000-"]
    assert Path(out_path).read_bytes() == payload
    assert not list((tmp_path / "agent_state" / "media_cache").glob("*.part"))


def test_stream_download_asset_redirect_range_resume_without_leaking_auth(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VCAT_ASSET_DOWNLOAD_RETRIES", "3")
    monkeypatch.setenv("VCAT_ASSET_DOWNLOAD_RETRY_BACKOFF", "0")

    payload = b"COS-DATA-" * 5000
    total_len = len(payload)
    sha = hashlib.sha256(payload).hexdigest()
    cos_requests: list[dict[str, Any]] = []

    class _FlakyStream(httpx.SyncByteStream):
        def __init__(self, chunk: bytes, fail_exc: Exception | None = None) -> None:
            self._chunk = chunk
            self._fail_exc = fail_exc

        def __iter__(self):
            yield self._chunk
            if self._fail_exc is not None:
                raise self._fail_exc

    def _srv_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/progress"):
            return httpx.Response(200, json={"ok": True})
        if request.url.path.startswith("/internal/agents/assets/"):
            return httpx.Response(302, headers={"Location": "https://cos.example.com/workshop-timeline-bundles/pm02/video.mp4?sign=abc"})
        return httpx.Response(404)

    def _cos_handler(request: httpx.Request) -> httpx.Response:
        cos_requests.append({"range": request.headers.get("range"), "auth": request.headers.get("authorization")})
        if len(cos_requests) == 1:
            return httpx.Response(
                200,
                headers={"Content-Length": str(total_len)},
                stream=_FlakyStream(payload[:15000], httpx.ReadTimeout("The read operation timed out")),
            )
        assert request.headers.get("range") == "bytes=15000-"
        return httpx.Response(
            206,
            headers={
                "Content-Length": str(total_len - 15000),
                "Content-Range": f"bytes 15000-{total_len - 1}/{total_len}",
            },
            stream=_FlakyStream(payload[15000:], None),
        )

    orig_client_cls = httpx.Client

    def _fake_client_factory(*args, **kwargs):
        return orig_client_cls(transport=httpx.MockTransport(_cos_handler))

    monkeypatch.setattr(VcatAgentRunner, "_validate_external_url", staticmethod(lambda _url: None))
    monkeypatch.setattr("executor.vcat_agent.httpx.Client", _fake_client_factory)

    runner = VcatAgentRunner(
        server_url="http://127.0.0.1:8787",
        mcp_url="http://127.0.0.1:3199/mcp",
        mcp_token="",
        state_dir=tmp_path / "agent_cos_state",
        server_http_client=orig_client_cls(base_url="http://127.0.0.1:8787", transport=httpx.MockTransport(_srv_handler)),
        mcp_http_client=orig_client_cls(),
    )
    runner.node_secret = "super_secret_token"

    out_path = runner._stream_download_asset(
        "act_cos_resume_01",
        {
            "asset_id": "timeline_bundle__pm02__presenter-source.mp4",
            "filename": "presenter-source.mp4",
            "sha256": sha,
            "bytes": total_len,
        },
    )
    assert len(cos_requests) == 2
    assert cos_requests[0] == {"range": None, "auth": None}
    assert cos_requests[1] == {"range": "bytes=15000-", "auth": None}
    assert Path(out_path).read_bytes() == payload


def test_local_sha256_reuse_avoids_loopback_redownload_and_isolates_output_path(tmp_path: Path):
    state_dir = tmp_path / "agent_reuse_state"
    network_gets: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/progress"):
            return httpx.Response(200, json={"ok": True})
        network_gets.append(request.url.path)
        return httpx.Response(500, text="should never hit network")

    runner = VcatAgentRunner(
        server_url="http://127.0.0.1:8787",
        mcp_url="http://127.0.0.1:3199/mcp",
        mcp_token="",
        state_dir=state_dir,
        server_http_client=httpx.Client(base_url="http://127.0.0.1:8787", transport=httpx.MockTransport(_handler)),
        mcp_http_client=httpx.Client(),
    )

    # Simulate Phase 1 (render.timeline_video) writing & registering outputs/pm_loop_01/video.mp4
    assert runner.local_assets is not None
    rendered_dir = runner.local_assets.outputs_dir / "pm_loop_01"
    rendered_dir.mkdir(parents=True, exist_ok=True)
    rendered_video = rendered_dir / "video.mp4"
    video_bytes = b"RENDERED-EXPLAINER-MP4-" * 2048
    rendered_video.write_bytes(video_bytes)
    entry = runner.local_assets.register(rendered_video, job_id="pm_loop_01", modality="video", title="explainer")
    expected_sha = hashlib.sha256(video_bytes).hexdigest()
    assert entry["sha256"] == expected_sha

    # Phase 2 (media.presenter_package) asks for timeline_bundle__pm_loop_01__explainer-source.mp4 with same sha256
    reused_path = Path(
        runner._stream_download_asset(
            "act_presenter_loop_01",
            {
                "asset_id": "timeline_bundle__pm_loop_01__explainer-source.mp4",
                "filename": "explainer-source.mp4",
                "sha256": expected_sha,
                "bytes": len(video_bytes),
            },
        )
    )
    assert network_gets == [], f"Expected 0 network downloads, got: {network_gets}"
    assert reused_path.read_bytes() == video_bytes
    # Must be copied into media_cache so Phase 2 writing outputs/pm_loop_01/video.mp4 cannot corrupt its own input!
    assert reused_path.resolve() != rendered_video.resolve()
    assert str(reused_path.resolve()).startswith(str(runner.cache_dir.resolve()))


def test_skill_plan_run_keepalive_preserves_downloading_and_uploading_progress(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("VCAT_SKILL_KEEPALIVE_INTERVAL", "0.06")

    progress_events: list[dict[str, Any]] = []
    payload = b"DEMO-VIDEO-BYTES-" * 256
    sha = hashlib.sha256(payload).hexdigest()

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/progress"):
            import json
            progress_events.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True})
        if request.url.path.startswith("/internal/agents/assets/"):
            # Delay streaming so keepalive fires during downloading stage
            time.sleep(0.18)
            return httpx.Response(200, content=payload, headers={"Content-Length": str(len(payload))})
        if request.url.path.startswith("/internal/agents/pixel-media/"):
            # Delay upload so keepalive fires during uploading stage
            time.sleep(0.18)
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404)

    runner = VcatAgentRunner(
        server_url="http://127.0.0.1:8787",
        mcp_url="http://127.0.0.1:3199/mcp",
        mcp_token="",
        state_dir=tmp_path / "agent_prog_state",
        server_http_client=httpx.Client(base_url="http://127.0.0.1:8787", transport=httpx.MockTransport(_handler)),
        mcp_http_client=httpx.Client(),
    )

    out_file = tmp_path / "agent_prog_state" / "workspace" / "outputs" / "pm_prog_01" / "video.mp4"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_bytes(b"FINAL-OUT-MP4")

    def _fake_run_plan(**kwargs):
        cb = kwargs["progress_cb"]
        cb("rendering", 50, "正在合成视频帧…")
        time.sleep(0.08)
        return {
            "job_id": "pm_prog_01",
            "outputs": [{"role": "video", "local_path": str(out_file), "mime_type": "video/mp4"}],
            "metrics": {},
        }

    assert runner.skill_runner is not None
    monkeypatch.setattr(runner.skill_runner, "run_plan", _fake_run_plan)

    cmd = {
        "action_id": "act_prog_01",
        "tool_name": "skill_plan_run",
        "lane": "skill_exec",
        "arguments": {
            "job_id": "pm_prog_01",
            "plan": {"steps": [{"op": "media.presenter_package", "params": {"input_file": "$ASSET:timeline_bundle__pm_prog_01__presenter-source.mp4"}}]},
            "cloud_upload": {
                "enabled": True,
                "targets": {"video": {"server_path": "/internal/agents/pixel-media/pm_prog_01/artifact/video", "content_type": "video/mp4"}},
            },
        },
        "media_refs": [
            {
                "asset_id": "timeline_bundle__pm_prog_01__presenter-source.mp4",
                "filename": "presenter-source.mp4",
                "sha256": sha,
                "bytes": len(payload),
            }
        ],
    }

    res = runner._handle_workshop_tool("act_prog_01", "skill_plan_run", cmd)
    assert res["cloud_uploads"]["video"]["ok"] is True

    stages = [e["stage"] for e in progress_events]
    # Downloading events must appear BEFORE rendering and never be overwritten by a bogus default "本机正在执行渲染任务…"
    assert "downloading" in stages
    assert "rendering" in stages
    assert "uploading" in stages
    first_render_idx = stages.index("rendering")
    assert all(e["stage"] == "downloading" for e in progress_events[:first_render_idx])
    assert sum(1 for e in progress_events[:first_render_idx] if e["stage"] == "downloading") >= 2
    assert all(e.get("detail") != "本机正在执行渲染任务…" for e in progress_events)
    first_upload_idx = stages.index("uploading")
    assert all(e["stage"] == "uploading" for e in progress_events[first_upload_idx:])
    assert sum(1 for e in progress_events[first_upload_idx:] if e["stage"] == "uploading") >= 2
