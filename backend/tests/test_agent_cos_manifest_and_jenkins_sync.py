"""Unit tests for pure-COS agent installer manifests and Jenkins server-side agent sync."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.app.local_workshop import packs
from backend.app.operations.agent_installer import resolve_gui_installers
from scripts import jenkins_agent_sync
from scripts import upload_cos_installers


def test_resolve_gui_installers_supports_pure_cos_manifest_without_local_binaries(tmp_path: Path) -> None:
    inst_dir = tmp_path / "agent-installers"
    inst_dir.mkdir(parents=True)
    cos_meta = {
        "updated_at": "2026-12-30T12:00:00+00:00",
        "source_hash": "abcd1234ef567890",
        "installers": {
            "macos_arm64": {
                "os_key": "macos_arm64",
                "filename": "AcquisitionAgent-macOS-arm64.pkg",
                "version": "3.8.1",
                "size_bytes": 41234567,
                "sha256": "a" * 64,
                "cos_object_key": "workshop-test-agent-installers/AcquisitionAgent-macOS-arm64.pkg",
                "storage_mode": "oss",
            }
        },
    }
    (inst_dir / "workshop_cos_manifest.json").write_text(json.dumps(cos_meta), encoding="utf-8")

    # Confirm no local .pkg binary exists on server disk
    assert not (inst_dir / "AcquisitionAgent-macOS-arm64.pkg").exists()

    resolved = resolve_gui_installers("http://103.236.78.56:28787", data_dir=tmp_path)
    arm = resolved["macos_arm64"]
    assert arm["available"] is True
    assert arm["source"] == "cos"
    assert arm["storage_mode"] == "oss"
    assert arm["version"] == "3.8.1"
    assert arm["size_bytes"] == 41234567
    assert arm["sha256"] == "a" * 64
    assert arm["cos_object_key"] == "workshop-test-agent-installers/AcquisitionAgent-macOS-arm64.pkg"
    assert arm["download_url"] == "http://103.236.78.56:28787/api/ops/agent/installer?os=macos_arm64"
    assert resolved["windows_x64"]["available"] is False


def test_sync_agent_installers_manifest_from_cos_and_pure_redirect(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("WORKSHOP_COS_NAMESPACE", "test")
    remote_manifest = {
        "version": "3.8.2",
        "source_hash": "1122334455667788",
        "source_commit": "a" * 40,
        "installers": {
            "macos_arm64": {
                "filename": "AcquisitionAgent-macOS-arm64.pkg",
                "size_bytes": 12345,
                "sha256": "1" * 64,
                "cos_object_key": "workshop-test-agent-installers/AcquisitionAgent-macOS-arm64.pkg",
            },
            "macos_x64": {
                "filename": "AcquisitionAgent-macOS-x64.pkg",
                "size_bytes": 23456,
                "sha256": "2" * 64,
                "cos_object_key": "workshop-test-agent-installers/AcquisitionAgent-macOS-x64.pkg",
            },
            "windows_x64": {
                "filename": "AcquisitionAgent-Windows-x64-Setup.exe",
                "size_bytes": 34567,
                "sha256": "3" * 64,
                "cos_object_key": "workshop-test-agent-installers/AcquisitionAgent-Windows-x64-Setup.exe",
            },
        },
    }

    head_calls: list[str] = []

    class FakeCos:
        def get_object_bytes(self, key: str, **kwargs):
            if key == "workshop-test-agent-installers/manifest.json":
                return json.dumps(remote_manifest).encode("utf-8")
            return None

        def head_object(self, key: str, **kwargs):
            head_calls.append(key)
            sizes = {
                "workshop-test-agent-installers/AcquisitionAgent-macOS-arm64.pkg": 12345,
                "workshop-test-agent-installers/AcquisitionAgent-macOS-x64.pkg": 23456,
                "workshop-test-agent-installers/AcquisitionAgent-Windows-x64-Setup.exe": 34567,
            }
            if key in sizes:
                return {"exists": True, "object_key": key, "size_bytes": sizes[key]}
            return None

        def presign_get_url(self, key: str, *, expires_in: int = 3600, attachment_filename: str | None = None):
            return f"https://fake.cos/{key}?fn={attachment_filename}"

    monkeypatch.setattr(packs, "get_workshop_cos_client", lambda data_dir=None: FakeCos())

    res = packs.sync_agent_installers_to_cos(tmp_path)
    assert res["ok"] is True
    assert res["mode"] == "cos_manifest_pull"
    assert sorted(res["skipped"]) == ["macos_arm64", "macos_x64", "windows_x64"]
    assert not (tmp_path / "agent-installers" / "AcquisitionAgent-macOS-arm64.pkg").exists()

    # Subsequent pure COS redirect should hit saved manifest without extra HEAD
    head_calls.clear()
    redir = packs.resolve_cos_agent_installer_redirect(tmp_path, "macos_arm64", local_file=None)
    assert redir == "https://fake.cos/workshop-test-agent-installers/AcquisitionAgent-macOS-arm64.pkg?fn=AcquisitionAgent-macOS-arm64.pkg"
    assert head_calls == []


def test_parse_systemd_cos_dropin(tmp_path: Path) -> None:
    env_file = tmp_path / "cos.env"
    env_file.write_text("COS_SECRET_ID=AKID_DEMO\nCOS_SECRET_KEY=SK_DEMO\n", encoding="utf-8")
    conf = tmp_path / "45-cos.conf"
    conf.write_text(
        f'[Service]\nEnvironmentFile=-{env_file}\nEnvironment="COS_BUCKET=huoke-workshop-1303033034"\nEnvironment=WORKSHOP_COS_NAMESPACE=test\n',
        encoding="utf-8",
    )
    parsed = jenkins_agent_sync.parse_env_or_systemd_file(conf)
    assert parsed["COS_SECRET_ID"] == "AKID_DEMO"
    assert parsed["COS_SECRET_KEY"] == "SK_DEMO"
    assert parsed["COS_BUCKET"] == "huoke-workshop-1303033034"
    assert parsed["WORKSHOP_COS_NAMESPACE"] == "test"


def test_jenkins_agent_sync_skips_actions_when_cos_matches_and_prunes_stale_binaries(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    commit = "b" * 40
    data_dir = tmp_path / "data"
    inst_dir = data_dir / "agent-installers"
    inst_dir.mkdir(parents=True)
    stale_pkg = inst_dir / "AcquisitionAgent-macOS-arm64.pkg"
    stale_pkg.write_bytes(b"stale-local-binary")

    remote_manifest = {
        "version": "3.8.5",
        "source_hash": "deadbeef12345678",
        "source_commit": commit,
        "installers": {
            "macos_arm64": {"filename": "AcquisitionAgent-macOS-arm64.pkg", "size_bytes": 100, "sha256": "1" * 64},
            "macos_x64": {"filename": "AcquisitionAgent-macOS-x64.pkg", "size_bytes": 200, "sha256": "2" * 64},
            "windows_x64": {"filename": "AcquisitionAgent-Windows-x64-Setup.exe", "size_bytes": 300, "sha256": "3" * 64},
        },
    }

    class FakeCos:
        def get_json(self, key: str):
            return remote_manifest if key == "workshop-test-agent-installers/manifest.json" else None

        def head_object(self, key: str):
            sizes = {
                "workshop-test-agent-installers/AcquisitionAgent-macOS-arm64.pkg": 100,
                "workshop-test-agent-installers/AcquisitionAgent-macOS-x64.pkg": 200,
                "workshop-test-agent-installers/AcquisitionAgent-Windows-x64-Setup.exe": 300,
            }
            if key in sizes:
                return {"exists": True, "object_key": key, "size_bytes": sizes[key]}
            return None

    with (
        patch.object(jenkins_agent_sync, "compute_source_hash", return_value="deadbeef12345678"),
        patch.object(jenkins_agent_sync, "resolve_cos_client", return_value=FakeCos()),
        patch.object(jenkins_agent_sync, "find_or_trigger_actions_run") as mock_actions,
        patch.object(
            jenkins_agent_sync,
            "trigger_online_node_upgrades",
            return_value={"skipped": False, "upgraded": [{"id": "n1", "name": "niekun-test"}], "failed": []},
        ) as mock_upgrade,
    ):
        res = jenkins_agent_sync.run_agent_sync(
            commit=commit,
            branch="test",
            repo_dir=tmp_path,
            cos_prefix="workshop-test-agent-installers",
            data_dir=data_dir,
            owner="",
            upgrade_online_nodes=True,
        )

    assert res["ok"] is True
    assert res["actions_run_id"] is None
    mock_actions.assert_not_called()
    mock_upgrade.assert_called_once()
    assert not stale_pkg.exists()
    assert (inst_dir / "manifest.json").is_file()
    assert (inst_dir / "workshop_cos_manifest.json").is_file()
    assert f"AGENT_SYNC_OK {commit}" in capsys.readouterr().out


def test_jenkins_agent_sync_triggers_actions_then_verifies_cos(tmp_path: Path) -> None:
    commit = "c" * 40
    data_dir = tmp_path / "data"
    state = {"uploaded": False}

    remote_manifest = {
        "version": "3.8.6",
        "source_hash": "cafebabe00112233",
        "source_commit": commit,
        "installers": {
            "macos_arm64": {"filename": "AcquisitionAgent-macOS-arm64.pkg", "size_bytes": 111, "sha256": "1" * 64},
            "macos_x64": {"filename": "AcquisitionAgent-macOS-x64.pkg", "size_bytes": 222, "sha256": "2" * 64},
            "windows_x64": {"filename": "AcquisitionAgent-Windows-x64-Setup.exe", "size_bytes": 333, "sha256": "3" * 64},
        },
    }

    class FakeCos:
        def get_json(self, key: str):
            return remote_manifest if state["uploaded"] and key.endswith("manifest.json") else None

        def head_object(self, key: str):
            if not state["uploaded"]:
                return None
            if key.endswith("arm64.pkg"):
                return {"exists": True, "size_bytes": 111}
            if key.endswith("x64.pkg"):
                return {"exists": True, "size_bytes": 222}
            if key.endswith(".exe"):
                return {"exists": True, "size_bytes": 333}
            return None

    def _fake_actions(**kwargs):
        state["uploaded"] = True
        return {"id": 998877, "status": "completed", "conclusion": "success"}

    with (
        patch.object(jenkins_agent_sync, "compute_source_hash", return_value="cafebabe00112233"),
        patch.object(jenkins_agent_sync, "resolve_cos_client", return_value=FakeCos()),
        patch.object(jenkins_agent_sync, "resolve_github_token", return_value="fake-token"),
        patch.object(jenkins_agent_sync, "find_or_trigger_actions_run", side_effect=_fake_actions) as mock_actions,
    ):
        res = jenkins_agent_sync.run_agent_sync(
            commit=commit,
            branch="main",
            repo_dir=tmp_path,
            cos_prefix="workshop-agent-installers",
            data_dir=data_dir,
            owner="",
            upgrade_online_nodes=False,
        )

    assert res["ok"] is True
    assert res["actions_run_id"] == 998877
    mock_actions.assert_called_once()
    written_meta = json.loads((data_dir / "agent-installers" / "workshop_cos_manifest.json").read_text(encoding="utf-8"))
    assert written_meta["source_hash"] == "cafebabe00112233"
    assert written_meta["installers"]["windows_x64"]["cos_object_key"] == "workshop-agent-installers/AcquisitionAgent-Windows-x64-Setup.exe"


def test_find_or_trigger_actions_run_retries_once_on_cancelled() -> None:
    commit = "d" * 40
    dispatches: list[dict] = []
    poll_seq = iter([
        # Initial list: none
        (200, {"workflow_runs": []}),
        # After dispatch #1: found run 101
        (200, {"workflow_runs": [{"id": 101, "head_sha": commit, "status": "queued", "created_at": "2099-01-01T00:00:00Z", "html_url": "https://gh/101"}]}),
        # Poll run 101 -> cancelled
        (200, {"id": 101, "status": "completed", "conclusion": "cancelled", "html_url": "https://gh/101"}),
        # After dispatch #2: found run 102 (101 excluded)
        (200, {"workflow_runs": [
            {"id": 102, "head_sha": commit, "status": "in_progress", "created_at": "2099-01-01T00:00:01Z", "html_url": "https://gh/102"},
            {"id": 101, "head_sha": commit, "status": "completed", "conclusion": "cancelled", "created_at": "2099-01-01T00:00:00Z", "html_url": "https://gh/101"},
        ]}),
        # Poll run 102 -> success
        (200, {"id": 102, "status": "completed", "conclusion": "success", "html_url": "https://gh/102"}),
    ])

    def _fake_api(method: str, path: str, **kwargs):
        if method == "POST":
            dispatches.append({"path": path, "payload": kwargs.get("payload")})
            return 204, {}
        return next(poll_seq)

    with (
        patch.object(jenkins_agent_sync, "github_api_request", side_effect=_fake_api),
        patch.object(jenkins_agent_sync.time, "sleep"),
    ):
        res = jenkins_agent_sync.find_or_trigger_actions_run(
            gh_repo="sonic7077/acquisition-space",
            workflow_file="build-agent-installers.yml",
            branch="test",
            commit=commit,
            release_tag="agent-installers-test",
            token="fake-token",
            wait_timeout=300,
            max_cancelled_retries=1,
        )

    assert res["id"] == 102
    assert len(dispatches) == 2


def test_main_prints_error_to_stdout_on_failure(capsys: pytest.CaptureFixture[str]) -> None:
    with patch.object(jenkins_agent_sync, "run_agent_sync", side_effect=RuntimeError("boom-cos-timeout")):
        with pytest.raises(RuntimeError, match="boom-cos-timeout"):
            jenkins_agent_sync.main(["--commit", "e" * 40, "--repo-dir", "/tmp"])
    assert "ERROR: boom-cos-timeout" in capsys.readouterr().out


def test_trigger_online_node_upgrades_sends_secure_cookie_on_loopback_http(tmp_path: Path) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    seen: dict[str, object] = {"logout": False, "upgraded_ids": []}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: dict, extra_headers: dict[str, str] | None = None) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def _has_session_cookie(self) -> bool:
            return "session=loopback-secure-token" in (self.headers.get("Cookie") or "")

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}") if length else {}
            if self.path == "/api/auth/login":
                if body.get("username") == "admin" and body.get("password") == "secret":
                    self._send_json(
                        200,
                        {"ok": True},
                        extra_headers={
                            "Set-Cookie": "session=loopback-secure-token; HttpOnly; Max-Age=43200; Path=/; SameSite=strict; Secure",
                        },
                    )
                else:
                    self._send_json(401, {"detail": "bad creds"})
                return
            if not self._has_session_cookie():
                self._send_json(401, {"detail": "请先登录"})
                return
            if self.path == "/api/ops/nodes/n1/upgrade":
                seen["upgraded_ids"].append("n1")  # type: ignore[union-attr]
                self._send_json(200, {"mode": "internal_self_upgrade", "target_version": "3.9.0", "message": "ok"})
                return
            if self.path == "/api/auth/logout":
                seen["logout"] = True
                self._send_json(200, {"ok": True})
                return
            self._send_json(404, {"detail": "not found"})

        def do_GET(self) -> None:
            if not self._has_session_cookie():
                self._send_json(401, {"detail": "请先登录"})
                return
            if self.path == "/api/ops/nodes":
                self._send_json(
                    200,
                    {
                        "nodes": [
                            {
                                "id": "n1",
                                "name": "online-outdated",
                                "effective_status": "online",
                                "supports_self_upgrade": True,
                                "upgrade_available": True,
                                "agent_version": "3.8.0",
                            },
                            {
                                "id": "n2",
                                "name": "online-latest",
                                "effective_status": "online",
                                "supports_self_upgrade": True,
                                "upgrade_available": False,
                                "agent_version": "3.9.0",
                            },
                        ]
                    },
                )
                return
            self._send_json(404, {"detail": "not found"})

    auth_file = tmp_path / "admin-auth.env"
    auth_file.write_text("ADMIN_USERNAME=admin\nADMIN_PASSWORD=secret\n", encoding="utf-8")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        res = jenkins_agent_sync.trigger_online_node_upgrades(
            server_url=f"http://127.0.0.1:{port}",
            admin_auth_file=auth_file,
            force_upgrade=False,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert res["skipped"] is False
    assert res["failed"] == []
    assert [item["id"] for item in res["upgraded"]] == ["n1"]
    assert seen["upgraded_ids"] == ["n1"]
    assert seen["logout"] is True


def test_trigger_online_node_upgrades_retries_transient_connection_refused(tmp_path: Path) -> None:
    from urllib.error import HTTPError, URLError
    import io

    auth_file = tmp_path / "admin-auth.env"
    auth_file.write_text("ADMIN_USERNAME=admin\nADMIN_PASSWORD=secret\n", encoding="utf-8")

    class _FakeResp:
        def __init__(self, payload: dict) -> None:
            self._raw = json.dumps(payload).encode("utf-8")

        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return self._raw

    calls: list[str] = []
    login_failures = [
        URLError(ConnectionRefusedError(111, "Connection refused")),
        URLError(ConnectionRefusedError(111, "Connection refused")),
    ]
    nodes_failures = [
        HTTPError("http://127.0.0.1:8787/api/ops/nodes", 503, "Service Unavailable", {}, io.BytesIO(b"")),
    ]

    class _FakeOpener:
        def open(self, req, timeout: int = 20):  # noqa: ANN001
            path = req.full_url.split(":8787", 1)[-1]
            calls.append(f"{req.get_method()} {path}")
            if path == "/api/auth/login":
                if login_failures:
                    raise login_failures.pop(0)
                return _FakeResp({"ok": True})
            if path == "/api/ops/nodes":
                if nodes_failures:
                    raise nodes_failures.pop(0)
                return _FakeResp({
                    "nodes": [
                        {
                            "id": "n1",
                            "name": "win-agent",
                            "effective_status": "online",
                            "supports_self_upgrade": True,
                            "upgrade_available": True,
                            "agent_version": "3.8.0",
                        }
                    ]
                })
            if path == "/api/ops/nodes/n1/upgrade":
                return _FakeResp({"mode": "internal_self_upgrade", "target_version": "3.9.1", "message": "ok"})
            if path == "/api/auth/logout":
                return _FakeResp({"ok": True})
            raise AssertionError(f"Unexpected path: {path}")

    with (
        patch.object(jenkins_agent_sync.urllib.request, "build_opener", return_value=_FakeOpener()),
        patch.object(jenkins_agent_sync.time, "sleep") as mock_sleep,
    ):
        res = jenkins_agent_sync.trigger_online_node_upgrades(
            server_url="http://127.0.0.1:8787",
            admin_auth_file=auth_file,
            retry_attempts=5,
            retry_delay=0.1,
        )

    assert res["skipped"] is False
    assert [item["id"] for item in res["upgraded"]] == ["n1"]
    assert calls.count("POST /api/auth/login") == 3
    assert calls.count("GET /api/ops/nodes") == 2
    assert mock_sleep.call_count == 3

    # Non-transient 401 should fail immediately without retrying.
    auth_calls = 0

    class _UnauthorizedOpener:
        def open(self, req, timeout: int = 20):  # noqa: ANN001
            nonlocal auth_calls
            auth_calls += 1
            raise HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b""))

    with (
        patch.object(jenkins_agent_sync.urllib.request, "build_opener", return_value=_UnauthorizedOpener()),
        patch.object(jenkins_agent_sync.time, "sleep") as mock_sleep_401,
    ):
        with pytest.raises(HTTPError) as exc_info:
            jenkins_agent_sync.trigger_online_node_upgrades(
                server_url="http://127.0.0.1:8787",
                admin_auth_file=auth_file,
                retry_attempts=5,
                retry_delay=0.1,
            )
    assert exc_info.value.code == 401
    assert auth_calls == 1
    mock_sleep_401.assert_not_called()


def test_cos_v5_presign_includes_sorted_query_params_and_headers() -> None:
    url = upload_cos_installers.cos_v5_presign(
        scheme="https",
        host="demo-123.cos.ap-beijing.myqcloud.com",
        secret_id="AKID_TEST",
        secret_key="SK_TEST",
        method="PUT",
        key="workshop-agent-installers/app.pkg",
        sign_headers={"Content-Length": "2048"},
        query_params={"uploadId": "uid-9", "partNumber": "2"},
        now_ts=1700000000,
    )
    assert "uploadId=uid-9&partNumber=2&q-sign-algorithm=sha1" in url
    assert "q-header-list=content-length%3Bhost" in url
    assert "q-url-param-list=partnumber%3Buploadid" in url


def test_cos_multipart_upload_retries_single_failed_part_and_merges(tmp_path: Path) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import hashlib
    import threading
    from urllib.parse import parse_qs, urlparse
    import xml.etree.ElementTree as ET

    objects: dict[str, bytes] = {}
    multipart_parts: dict[str, dict[int, bytes]] = {}
    part_attempts: dict[int, int] = {}
    upload_order: list[str] = []

    class MockCosHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            key = parsed.path.lstrip("/")
            qs = parse_qs(parsed.query, keep_blank_values=True)
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length else b""

            if "uploads" in qs:
                uid = f"upload-{len(multipart_parts) + 1}"
                multipart_parts[uid] = {}
                resp = f"<InitiateMultipartUploadResult><UploadId>{uid}</UploadId></InitiateMultipartUploadResult>".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
                return

            if "uploadId" in qs:
                uid = qs["uploadId"][0]
                root = ET.fromstring(body.decode("utf-8"))
                merged = bytearray()
                for part_el in root.findall("Part"):
                    pnum = int(part_el.findtext("PartNumber") or "0")
                    merged.extend(multipart_parts[uid][pnum])
                objects[key] = bytes(merged)
                upload_order.append(key)
                resp = b"<CompleteMultipartUploadResult><ETag>\"merged-etag\"</ETag></CompleteMultipartUploadResult>"
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
                return

            self.send_response(400)
            self.end_headers()

        def do_PUT(self) -> None:
            parsed = urlparse(self.path)
            key = parsed.path.lstrip("/")
            qs = parse_qs(parsed.query, keep_blank_values=True)
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length else b""

            if "partNumber" in qs and "uploadId" in qs:
                pnum = int(qs["partNumber"][0])
                uid = qs["uploadId"][0]
                part_attempts[pnum] = part_attempts.get(pnum, 0) + 1
                # Inject 2 transient failures ONLY for part 2 to prove per-part retry isolation.
                if pnum == 2 and part_attempts[pnum] <= 2:
                    self.send_response(503)
                    self.end_headers()
                    self.wfile.write(b"transient cos hiccup")
                    return
                multipart_parts[uid][pnum] = body
                etag = f'"{hashlib.md5(body).hexdigest()}"'
                self.send_response(200)
                self.send_header("ETag", etag)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            objects[key] = body
            upload_order.append(key)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_HEAD(self) -> None:
            key = urlparse(self.path).path.lstrip("/")
            if key not in objects:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(objects[key])))
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), MockCosHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    # 2500 bytes split by 1024-byte part_size -> 3 parts (1024 + 1024 + 452)
    payload_bytes = bytes((i * 31) % 256 for i in range(2500))
    pkg_file = bundle_dir / "AcquisitionAgent-macOS-x64.pkg"
    pkg_file.write_bytes(payload_bytes)
    manifest_file = bundle_dir / "manifest.json"
    manifest_file.write_text(
        json.dumps({
            "source_hash": "a1b2c3d4e5f60708",
            "cos_bucket": "demo-bucket",
            "cos_region": "ap-beijing",
            "cos_prefix": "workshop-agent-installers",
            "installers": {
                "macos_x64": {
                    "filename": "AcquisitionAgent-macOS-x64.pkg",
                    "cos_object_key": "workshop-agent-installers/AcquisitionAgent-macOS-x64.pkg",
                }
            },
        }),
        encoding="utf-8",
    )

    try:
        with patch.object(upload_cos_installers.time, "sleep"):
            res = upload_cos_installers.sync_bundle_to_cos(
                bundle_dir=bundle_dir,
                manifest_path=manifest_file,
                secret_id="AKID_DEMO",
                secret_key="SK_DEMO",
                endpoint=f"http://127.0.0.1:{port}",
                part_size=1024,
                max_attempts=5,
            )
    finally:
        server.shutdown()
        server.server_close()

    assert res["uploaded_keys"] == [
        "workshop-agent-installers/AcquisitionAgent-macOS-x64.pkg",
        "workshop-agent-installers/manifest.json",
    ]
    assert upload_order == [
        "workshop-agent-installers/AcquisitionAgent-macOS-x64.pkg",
        "workshop-agent-installers/manifest.json",
    ]
    assert objects["workshop-agent-installers/AcquisitionAgent-macOS-x64.pkg"] == payload_bytes
    assert part_attempts == {1: 1, 2: 3, 3: 1}


def test_cos_multipart_upload_aborts_on_unrecoverable_part_failure(tmp_path: Path) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from urllib.parse import parse_qs, urlparse

    aborted: list[str] = []

    class FailingCosHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:
            qs = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            if "uploads" in qs:
                resp = b"<InitiateMultipartUploadResult><UploadId>abort-me-1</UploadId></InitiateMultipartUploadResult>"
                self.send_response(200)
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
                return
            self.send_response(500)
            self.end_headers()

        def do_PUT(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            if length:
                self.rfile.read(length)
            qs = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            pnum = int(qs.get("partNumber", ["0"])[0])
            if pnum == 1:
                self.send_response(200)
                self.send_header("ETag", '"etag-1"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(503)
            self.end_headers()

        def do_DELETE(self) -> None:
            qs = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            if "uploadId" in qs:
                aborted.append(qs["uploadId"][0])
            self.send_response(204)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), FailingCosHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    pkg_file = tmp_path / "broken.pkg"
    pkg_file.write_bytes(b"x" * 2048)

    uploader = upload_cos_installers.CosMultipartUploader(
        bucket="demo-bucket",
        region="ap-beijing",
        secret_id="AKID_DEMO",
        secret_key="SK_DEMO",
        endpoint=f"http://127.0.0.1:{port}",
        part_size=1024,
        max_attempts=2,
    )
    try:
        with patch.object(upload_cos_installers.time, "sleep"):
            with pytest.raises(SystemExit, match="Failed to upload"):
                uploader.upload_file(pkg_file, "workshop-agent-installers/broken.pkg", "application/octet-stream")
    finally:
        server.shutdown()
        server.server_close()

    assert aborted == ["abort-me-1"]
    assert uploader._active_uploads == set()


def test_cos_concurrent_multipart_uploads_race_free_sorted_merge_and_manifest_last(tmp_path: Path) -> None:
    """Verify multi-file + multi-part concurrency has zero temp-file race, sorts PartNumber ascending,
    retries transient failed parts independently, and uploads manifest.json strictly last."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import hashlib
    import threading
    import time as _real_time
    real_sleep = _real_time.sleep
    from urllib.parse import parse_qs, urlparse
    import xml.etree.ElementTree as ET

    lock = threading.Lock()
    objects: dict[str, bytes] = {}
    multipart_parts: dict[str, dict[int, bytes]] = {}
    complete_part_orders: dict[str, list[int]] = {}
    part_attempts: dict[tuple[str, int], int] = {}
    upload_order: list[str] = []
    inflight = {"cur": 0, "max": 0}
    uid_seq = {"n": 0}

    class ConcurrentMockCosHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            key = parsed.path.lstrip("/")
            qs = parse_qs(parsed.query, keep_blank_values=True)
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length else b""

            if "uploads" in qs:
                with lock:
                    uid_seq["n"] += 1
                    uid = f"concurrent-uid-{uid_seq['n']}"
                    multipart_parts[uid] = {}
                resp = f"<InitiateMultipartUploadResult><UploadId>{uid}</UploadId></InitiateMultipartUploadResult>".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
                return

            if "uploadId" in qs:
                uid = qs["uploadId"][0]
                root = ET.fromstring(body.decode("utf-8"))
                order: list[int] = []
                merged = bytearray()
                with lock:
                    for part_el in root.findall("Part"):
                        pnum = int(part_el.findtext("PartNumber") or "0")
                        order.append(pnum)
                        merged.extend(multipart_parts[uid][pnum])
                    objects[key] = bytes(merged)
                    complete_part_orders[key] = order
                    upload_order.append(key)
                resp = b'<CompleteMultipartUploadResult><ETag>"merged-concurrent"</ETag></CompleteMultipartUploadResult>'
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
                return

            self.send_response(400)
            self.end_headers()

        def do_PUT(self) -> None:
            parsed = urlparse(self.path)
            key = parsed.path.lstrip("/")
            qs = parse_qs(parsed.query, keep_blank_values=True)
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length else b""

            if "partNumber" in qs and "uploadId" in qs:
                pnum = int(qs["partNumber"][0])
                uid = qs["uploadId"][0]
                with lock:
                    inflight["cur"] += 1
                    inflight["max"] = max(inflight["max"], inflight["cur"])
                    attempt = part_attempts.get((key, pnum), 0) + 1
                    part_attempts[(key, pnum)] = attempt
                try:
                    # Delay earlier parts slightly so higher part numbers finish first (forces out-of-order completion).
                    real_sleep(0.04 if pnum <= 2 else 0.01)
                    if pnum == 3 and attempt <= 2:
                        self.send_response(503)
                        self.end_headers()
                        self.wfile.write(b"transient blackhole")
                        return
                    with lock:
                        multipart_parts[uid][pnum] = body
                    etag = f'"{hashlib.md5(body).hexdigest()}"'
                    self.send_response(200)
                    self.send_header("ETag", etag)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                finally:
                    with lock:
                        inflight["cur"] -= 1

            with lock:
                objects[key] = body
                upload_order.append(key)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_HEAD(self) -> None:
            key = urlparse(self.path).path.lstrip("/")
            with lock:
                data = objects.get(key)
            if data is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), ConcurrentMockCosHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    files_spec = {
        "macos_arm64": ("AcquisitionAgent-macOS-arm64.pkg", bytes((i * 17 + 3) % 256 for i in range(6500))),
        "macos_x64": ("AcquisitionAgent-macOS-x64.pkg", bytes((i * 29 + 7) % 256 for i in range(6900))),
        "windows_x64": ("AcquisitionAgent-Windows-x64-Setup.exe", bytes((i * 43 + 11) % 256 for i in range(6200))),
    }
    installers_meta: dict[str, dict[str, object]] = {}
    for os_key, (fname, data) in files_spec.items():
        (bundle_dir / fname).write_bytes(data)
        installers_meta[os_key] = {
            "filename": fname,
            "size_bytes": len(data),
            "cos_object_key": f"workshop-agent-installers/{fname}",
        }
    manifest_file = bundle_dir / "manifest.json"
    manifest_file.write_text(
        json.dumps({
            "source_hash": "0123456789abcdef",
            "cos_bucket": "demo-bucket",
            "cos_region": "ap-beijing",
            "cos_prefix": "workshop-agent-installers",
            "installers": installers_meta,
        }),
        encoding="utf-8",
    )

    try:
        with patch.object(upload_cos_installers.time, "sleep"):
            res = upload_cos_installers.sync_bundle_to_cos(
                bundle_dir=bundle_dir,
                manifest_path=manifest_file,
                secret_id="AKID_DEMO",
                secret_key="SK_DEMO",
                endpoint=f"http://127.0.0.1:{port}",
                part_size=1024,
                max_attempts=6,
                part_workers=4,
                file_workers=3,
            )
    finally:
        server.shutdown()
        server.server_close()

    assert inflight["max"] >= 2, f"Expected concurrent part uploads, got max inflight={inflight['max']}"
    assert upload_order[-1] == "workshop-agent-installers/manifest.json"
    for _os_key, (fname, expected_bytes) in files_spec.items():
        obj_key = f"workshop-agent-installers/{fname}"
        assert objects[obj_key] == expected_bytes
        expected_parts = (len(expected_bytes) + 1024 - 1) // 1024
        assert complete_part_orders[obj_key] == list(range(1, expected_parts + 1))
        assert part_attempts[(obj_key, 3)] == 3
    assert res["uploaded_keys"][-1] == "workshop-agent-installers/manifest.json"


def test_cos_per_runner_single_upload_and_verify_existing_fallback_plus_stale_cleanup(tmp_path: Path) -> None:
    """Verify per-runner --single-file uploads are skipped via HEAD in merge-manifest while missing binaries
    fall back to upload, and stale incomplete multipart uploads older than threshold are aborted."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import hashlib
    import threading
    from urllib.parse import parse_qs, urlparse
    import xml.etree.ElementTree as ET

    lock = threading.Lock()
    objects: dict[str, bytes] = {}
    object_meta_sha: dict[str, str] = {}
    upload_meta_sha: dict[str, str] = {}
    multipart_parts: dict[str, dict[int, bytes]] = {}
    aborted_stale: list[tuple[str, str]] = []
    put_or_complete_keys: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:
            qs = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            if "uploads" in qs:
                resp = (
                    b"<ListMultipartUploadsResult>"
                    b"<Upload><Key>workshop-agent-installers/old.exe</Key>"
                    b"<UploadId>stale-uid-1</UploadId><Initiated>2020-01-01T00:00:00.000Z</Initiated></Upload>"
                    b"<Upload><Key>workshop-agent-installers/fresh.exe</Key>"
                    b"<UploadId>fresh-uid-2</UploadId><Initiated>2099-01-01T00:00:00.000Z</Initiated></Upload>"
                    b"</ListMultipartUploadsResult>"
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/xml")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
                return
            self.send_response(404)
            self.end_headers()

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query, keep_blank_values=True)
            with lock:
                aborted_stale.append((parsed.path.lstrip("/"), qs.get("uploadId", [""])[0]))
            self.send_response(204)
            self.end_headers()

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            key = parsed.path.lstrip("/")
            qs = parse_qs(parsed.query, keep_blank_values=True)
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length else b""
            if "uploads" in qs:
                uid = f"u-{len(multipart_parts) + 1}"
                with lock:
                    multipart_parts[uid] = {}
                    upload_meta_sha[uid] = (self.headers.get("x-cos-meta-sha256") or "").strip().lower()
                resp = f"<InitiateMultipartUploadResult><UploadId>{uid}</UploadId></InitiateMultipartUploadResult>".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
                return
            if "uploadId" in qs:
                uid = qs["uploadId"][0]
                root = ET.fromstring(body.decode("utf-8"))
                merged = bytearray()
                with lock:
                    for part_el in root.findall("Part"):
                        merged.extend(multipart_parts[uid][int(part_el.findtext("PartNumber") or "0")])
                    objects[key] = bytes(merged)
                    if upload_meta_sha.get(uid):
                        object_meta_sha[key] = upload_meta_sha[uid]
                    put_or_complete_keys.append(key)
                resp = b'<CompleteMultipartUploadResult><ETag>"ok"</ETag></CompleteMultipartUploadResult>'
                self.send_response(200)
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
                return
            self.send_response(400)
            self.end_headers()

        def do_PUT(self) -> None:
            parsed = urlparse(self.path)
            key = parsed.path.lstrip("/")
            qs = parse_qs(parsed.query, keep_blank_values=True)
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length else b""
            if "partNumber" in qs and "uploadId" in qs:
                uid = qs["uploadId"][0]
                pnum = int(qs["partNumber"][0])
                with lock:
                    multipart_parts[uid][pnum] = body
                self.send_response(200)
                self.send_header("ETag", f'"{hashlib.md5(body).hexdigest()}"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            with lock:
                objects[key] = body
                if self.headers.get("x-cos-meta-sha256"):
                    object_meta_sha[key] = self.headers["x-cos-meta-sha256"].strip().lower()
                put_or_complete_keys.append(key)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_HEAD(self) -> None:
            key = urlparse(self.path).path.lstrip("/")
            with lock:
                data = objects.get(key)
                msha = object_meta_sha.get(key, "")
            if data is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            if msha:
                self.send_header("x-cos-meta-sha256", msha)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    arm_file = bundle_dir / "AcquisitionAgent-macOS-arm64.pkg"
    win_file = bundle_dir / "AcquisitionAgent-Windows-x64-Setup.exe"
    arm_file.write_bytes(b"A" * 2600)
    win_file.write_bytes(b"W" * 2400)
    manifest_file = bundle_dir / "manifest.json"
    manifest_file.write_text(
        json.dumps({
            "source_hash": "fedcba9876543210",
            "cos_bucket": "demo-bucket",
            "cos_region": "ap-beijing",
            "cos_prefix": "workshop-agent-installers",
            "installers": {
                "macos_arm64": {"filename": arm_file.name, "cos_object_key": f"workshop-agent-installers/{arm_file.name}"},
                "windows_x64": {"filename": win_file.name, "cos_object_key": f"workshop-agent-installers/{win_file.name}"},
            },
        }),
        encoding="utf-8",
    )

    try:
        with patch.object(upload_cos_installers.time, "sleep"):
            # Simulate macOS runner pre-uploading arm64 while Windows runner skipped
            upload_cos_installers.upload_single_installer_to_cos(
                local_file=arm_file,
                object_key=f"workshop-agent-installers/{arm_file.name}",
                secret_id="AKID_DEMO",
                secret_key="SK_DEMO",
                endpoint=f"http://127.0.0.1:{port}",
                part_size=1024,
                part_workers=3,
            )
            put_or_complete_keys.clear()

            res = upload_cos_installers.sync_bundle_to_cos(
                bundle_dir=bundle_dir,
                manifest_path=manifest_file,
                secret_id="AKID_DEMO",
                secret_key="SK_DEMO",
                endpoint=f"http://127.0.0.1:{port}",
                part_size=1024,
                part_workers=4,
                file_workers=2,
                verify_existing_binaries=True,
                cleanup_stale_uploads_hours=1.0,
            )
    finally:
        server.shutdown()
        server.server_close()

    assert res["verified_existing_keys"] == [f"workshop-agent-installers/{arm_file.name}"]
    assert put_or_complete_keys == [
        f"workshop-agent-installers/{win_file.name}",
        "workshop-agent-installers/manifest.json",
    ]
    assert aborted_stale == [("workshop-agent-installers/old.exe", "stale-uid-1")]
    assert objects[f"workshop-agent-installers/{win_file.name}"] == b"W" * 2400


def test_build_agent_installers_workflow_yaml_valid_and_configured_for_parallel_cos() -> None:
    import yaml

    wf_path = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "build-agent-installers.yml"
    raw = wf_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)
    jobs = parsed["jobs"]
    assert set(jobs.keys()) >= {"build-macos", "build-windows", "merge-manifest"}
    assert "--single-file" in raw
    assert "--verify-existing-binaries" in raw
    assert "--part-workers 3" in raw
    assert "--file-workers 2" in raw
    assert "--part-workers 2" in raw
    assert "--connect-timeout 12" in raw
    assert "--part-max-time 35" in raw
    assert "--speed-limit 4096" in raw
    assert "--speed-time 20" in raw
    assert "--max-attempts 12" in raw
    assert "COS_ENDPOINT" in raw
    assert "AGENT_COS_BUCKET" in raw
    assert "AGENT_COS_ENDPOINT" in raw


def test_agent_installer_dedicated_cos_bucket_redirects_to_standard_regional_endpoint_without_affecting_browser_bucket(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("COS_BUCKET", "huokekongjian-lite-1303033034")
    monkeypatch.setenv("COS_REGION", "ap-beijing")
    monkeypatch.setenv("COS_SECRET_ID", "AKID_DEMO")
    monkeypatch.setenv("COS_SECRET_KEY", "SK_DEMO")
    monkeypatch.delenv("WORKSHOP_OSS_BUCKET", raising=False)
    monkeypatch.delenv("AGENT_COS_BUCKET", raising=False)

    inst_dir = tmp_path / "agent-installers"
    inst_dir.mkdir(parents=True)
    (inst_dir / "workshop_cos_manifest.json").write_text(
        json.dumps({
            "updated_at": "2026-12-31T14:00:00+00:00",
            "source_hash": "abcd1234ef567890",
            "cos_bucket": "huoke-workshop-1303033034",
            "cos_region": "ap-beijing",
            "cos_prefix": "workshop-agent-installers",
            "installers": {
                "macos_arm64": {
                    "os_key": "macos_arm64",
                    "filename": "AcquisitionAgent-macOS-arm64.pkg",
                    "version": "3.9.0",
                    "size_bytes": 16362811,
                    "sha256": "a" * 64,
                    "cos_object_key": "workshop-agent-installers/AcquisitionAgent-macOS-arm64.pkg",
                    "storage_mode": "oss",
                }
            },
        }),
        encoding="utf-8",
    )

    # Default workshop/browser upload COS client stays on huokekongjian-lite untouched.
    base_cos = packs.get_workshop_cos_client(tmp_path)
    assert base_cos is not None
    assert base_cos.bucket == "huokekongjian-lite-1303033034"

    # Agent installer 302 redirect uses the dedicated bucket's standard regional download endpoint (no accelerate fee).
    redir = packs.resolve_cos_agent_installer_redirect(tmp_path, "macos_arm64", local_file=None)
    assert redir is not None
    assert redir.startswith("https://huoke-workshop-1303033034.cos.ap-beijing.myqcloud.com/workshop-agent-installers/AcquisitionAgent-macOS-arm64.pkg?")
    assert ".cos.accelerate." not in redir

    cat = packs.get_workshop_downloads_catalog(tmp_path)
    arm_meta = cat["installers"]["macos_arm64"]
    assert arm_meta["cos_bucket"] == "huoke-workshop-1303033034"
    assert arm_meta["direct_cos_url"].startswith("https://huoke-workshop-1303033034.cos.ap-beijing.myqcloud.com/")


def test_jenkins_agent_sync_dedicated_cos_bucket_override_and_manifest_persistence(tmp_path: Path) -> None:
    env_file = tmp_path / "cos.env"
    env_file.write_text(
        "COS_SECRET_ID=AKID_PROD\nCOS_SECRET_KEY=SK_PROD\n"
        "COS_BUCKET=huokekongjian-lite-1303033034\nCOS_REGION=ap-beijing\n"
        "COS_ENDPOINT=https://huokekongjian-lite-1303033034.cos.ap-beijing.myqcloud.com\n",
        encoding="utf-8",
    )
    cos = jenkins_agent_sync.resolve_cos_client(env_file, bucket_override="huoke-workshop-1303033034")
    assert cos.bucket == "huoke-workshop-1303033034"
    assert cos.host == "huoke-workshop-1303033034.cos.ap-beijing.myqcloud.com"

    jenkins_agent_sync.write_server_cos_manifests(
        tmp_path / "data",
        {
            "version": "3.9.0",
            "source_hash": "1234567890abcdef",
            "source_commit": "f" * 40,
            "cos_bucket": "huoke-workshop-1303033034",
            "cos_region": "ap-beijing",
            "cos_prefix": "workshop-agent-installers",
            "installers": {
                "macos_arm64": {
                    "filename": "AcquisitionAgent-macOS-arm64.pkg",
                    "size_bytes": 123,
                    "sha256": "1" * 64,
                    "cos_object_key": "workshop-agent-installers/AcquisitionAgent-macOS-arm64.pkg",
                }
            },
        },
        owner="",
    )
    saved_meta = json.loads((tmp_path / "data" / "agent-installers" / "workshop_cos_manifest.json").read_text(encoding="utf-8"))
    assert saved_meta["cos_bucket"] == "huoke-workshop-1303033034"
    assert saved_meta["cos_region"] == "ap-beijing"


def test_cos_uploader_disables_speed_guard_when_zero(tmp_path: Path) -> None:
    captured_cmds: list[list[str]] = []

    class _FakeCompleted:
        returncode = 0
        stdout = "200 102400"
        stderr = ""

    def _fake_run(cmd: list[str], **_kwargs: object) -> _FakeCompleted:
        captured_cmds.append(cmd)
        return _FakeCompleted()

    uploader = upload_cos_installers.CosMultipartUploader(
        bucket="demo-bucket",
        region="ap-beijing",
        secret_id="AKID",
        secret_key="SK",
        speed_limit=0,
        speed_time=0,
    )
    with patch.object(upload_cos_installers.subprocess, "run", side_effect=_fake_run):
        uploader._run_curl(method="PUT", url="https://example.invalid/obj", use_speed_guard=True, tmp_dir=tmp_path)

    assert captured_cmds
    assert "--speed-limit" not in captured_cmds[0]
    assert "--speed-time" not in captured_cmds[0]


