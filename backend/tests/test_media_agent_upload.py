"""Comprehensive L1 tests for dual-mode Agent direct media upload, LAN routing, hot-standby replication, local-path publish, and GC."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import threading
import time
from urllib.parse import quote

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select

from backend.app.db import (
    AssetReplica,
    AssetReplicationJob,
    ExecutorNode,
    NetworkRouteCache,
    NodeLinkMetric,
    PlatformAccount,
    PublishAttempt,
    PublishTarget,
    Record,
)
from backend.app.main import create_app
from backend.app.operations.media_storage import (
    is_safe_relative_path,
    resolve_file_storage_mode,
    resolve_node_local_path,
    sign_commit_receipt,
    sign_media_ticket,
    verify_commit_receipt,
    verify_media_ticket,
)
from backend.app.publish_service.scheduler import run_once as run_publish_scheduler_once
from backend.tests.test_operations import start_mock_mcp_server
from executor.vcat_agent import VcatAgentRunner, cleanup_media_cache


VALID_MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"A" * 8192
VALID_MP4_2 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"B" * 12288
VALID_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 128


def _login_admin(client: TestClient) -> None:
    r = client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
    assert r.status_code == 200, r.text


def _seed_approved_draft(client: TestClient, title: str = "直传测试稿件") -> tuple[str, str]:
    team = client.post("/api/teams", json={"name": f"团队-{title}"}).json()
    ip = client.post("/api/ips", json={"name": f"IP-{title}", "team_id": team["id"]}).json()
    prev = client.post(
        "/api/knowledge/preview",
        data={"category_id": "product-medical-standard"},
        files={"files": ("facts.md", b"Verified facts for media agent tests.", "text/markdown")},
    )
    assert prev.status_code == 200, prev.text
    conf = client.post("/api/knowledge/confirm", json={"batch_id": prev.json()["id"]})
    assert conf.status_code == 200, conf.text
    doc = conf.json()["items"][0]
    client.patch(f"/api/knowledge/{doc['id']}", json={"status": "verified"})
    draft = client.post(
        "/api/drafts",
        json={
            "ip_id": ip["id"],
            "title": title,
            "body": "基于实证核验的视频口播测试文案内容。",
            "sources": [{"id": doc["id"], "hash": doc["hash"], "title": doc["title"]}],
        },
    ).json()
    approved = client.post(f"/api/drafts/{draft['id']}/approve", json={"version": draft["version"]})
    assert approved.status_code == 200, approved.text
    return ip["id"], draft["id"]


def _register_agent(
    client: TestClient,
    *,
    tmp_path: Path,
    name: str,
    mcp_url: str,
    mcp_token: str = "mock-mcp-token-secret",
    node_scope: str = "server_relay",
    lan_zone: str | None = None,
    upload_tls_cert: str = "",
    upload_tls_key: str = "",
    upload_advertise_urls: str = "",
    peer_ca_bundle: str = "",
) -> VcatAgentRunner:
    pair = client.post("/api/ops/nodes/pair-code", json={"node_scope": node_scope, "label": name})
    assert pair.status_code == 200, pair.text
    pair_code = pair.json()["pair_code"]

    state_dir = tmp_path / f"agent_{name}"
    runner = VcatAgentRunner(
        server_url="http://testserver",
        mcp_url=mcp_url,
        mcp_token=mcp_token,
        state_dir=state_dir,
        mode="server_managed" if node_scope == "server_relay" else "client_local",
        node_name=name,
        min_interval_sec=0.0,
        poll_wait=0.0,
        server_http_client=client,
        upload_enabled=True,
        upload_bind="127.0.0.1",
        upload_port=0,
        upload_tls_cert=upload_tls_cert,
        upload_tls_key=upload_tls_key,
        upload_advertise_urls=upload_advertise_urls,
        lan_zone=lan_zone,
        peer_ca_bundle=peer_ca_bundle,
    )
    runner.start_media_server()
    assert runner.media_server_running and runner._actual_upload_port > 0
    runner.register(pair_code, name)
    runner.heartbeat_once()
    return runner


def _drain_agent_in_background(runners: list[VcatAgentRunner], stop_ev: threading.Event) -> threading.Thread:
    def _loop():
        while not stop_ev.is_set():
            did = False
            for r in runners:
                try:
                    if r.poll_once():
                        did = True
                except Exception:
                    pass
            if not did:
                time.sleep(0.03)

    t = threading.Thread(target=_loop, daemon=True)
    t.start()
    return t


def test_media_storage_config_validation_and_routing_split(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path / "data")
    with TestClient(app) as client:
        _login_admin(client)
        s = client.get("/api/settings").json()
        ms = s["media_storage"]
        assert ms["upload_mode"] == "server"
        assert ms["routing_policy"] == "by_type"
        assert ms["video_storage_mode"] == "agent"
        assert ms["image_storage_mode"] == "server"
        assert ms["hot_standby_replicas"] == 2

        # Reject invalid values
        bad = client.put("/api/settings", json={"media_storage": {"hot_standby_replicas": 15}})
        assert bad.status_code == 422
        bad2 = client.put("/api/settings", json={"media_storage": {"upload_mode": "invalid"}})
        assert bad2.status_code == 422
        bad3 = client.put("/api/settings", json={"media_storage": {"unknown_key": 1}})
        assert bad3.status_code == 422

        # Valid update
        ok = client.put(
            "/api/settings",
            json={
                "media_storage": {
                    "upload_mode": "agent",
                    "routing_policy": "type_and_size",
                    "agent_size_threshold_mb": 12.5,
                    "hot_standby_replicas": 3,
                    "prefer_lan": True,
                }
            },
        )
        assert ok.status_code == 200, ok.text
        ms2 = ok.json()["media_storage"]
        assert ms2["upload_mode"] == "agent"
        assert ms2["routing_policy"] == "type_and_size"
        assert ms2["agent_size_threshold_mb"] == 12.5
        assert ms2["hot_standby_replicas"] == 3

        # Policy endpoint visible to logged-in users
        pol = client.get("/api/assets/storage-policy")
        assert pol.status_code == 200
        assert pol.json()["upload_mode"] == "agent"

    # Unit checks for resolve_file_storage_mode
    assert resolve_file_storage_mode({"upload_mode": "server"}, asset_type="video", file_bytes=50 * 1024 * 1024) == "server"
    assert resolve_file_storage_mode({"upload_mode": "agent", "routing_policy": "by_type"}, asset_type="video", file_bytes=1024) == "agent"
    assert resolve_file_storage_mode({"upload_mode": "agent", "routing_policy": "by_type"}, asset_type="cover", file_bytes=1024) == "server"
    assert (
        resolve_file_storage_mode(
            {"upload_mode": "agent", "routing_policy": "by_size", "agent_size_threshold_mb": 5},
            asset_type="cover",
            file_bytes=6 * 1024 * 1024,
        )
        == "agent"
    )
    assert (
        resolve_file_storage_mode(
            {"upload_mode": "agent", "routing_policy": "type_and_size", "agent_size_threshold_mb": 10},
            asset_type="video",
            file_bytes=2 * 1024 * 1024,
        )
        == "server"
    )
    assert (
        resolve_file_storage_mode(
            {"upload_mode": "agent", "routing_policy": "type_and_size", "agent_size_threshold_mb": 10},
            asset_type="video",
            file_bytes=20 * 1024 * 1024,
        )
        == "agent"
    )


def test_ticket_receipt_security_and_cross_os_paths() -> None:
    key = "vcat_upk_test_secret_key_123456"
    now_ts = 1_800_000_000.0
    tok = sign_media_ticket(key, {"purpose": "upload", "asset_id": "a1", "node_id": "n1", "exp": now_ts + 60})
    claims = verify_media_ticket(key, tok, expected_purpose="upload", now_ts=now_ts)
    assert claims["asset_id"] == "a1"

    # Tampered signature rejected
    tampered = tok[:-4] + ("AAAA" if tok[-4:] != "AAAA" else "BBBB")
    with pytest.raises(ValueError):
        verify_media_ticket(key, tampered, expected_purpose="upload", now_ts=now_ts)

    # Expired ticket rejected
    with pytest.raises(ValueError):
        verify_media_ticket(key, tok, expected_purpose="upload", now_ts=now_ts + 120)

    # Wrong purpose rejected
    with pytest.raises(ValueError):
        verify_media_ticket(key, tok, expected_purpose="read", now_ts=now_ts)

    # Receipt anti-forgery
    rec = sign_commit_receipt(key, {"asset_id": "a1", "node_id": "n1", "relative_path": "a1_abc.mp4", "sha256": "0" * 64, "bytes": 100})
    assert verify_commit_receipt(key, rec)["relative_path"] == "a1_abc.mp4"
    forged = {**rec, "relative_path": "evil.mp4"}
    with pytest.raises(ValueError):
        verify_commit_receipt(key, forged)

    # Safe relative path checks
    assert is_safe_relative_path("abc123_deadbeef.mp4")
    for bad_path in ("../etc/passwd", "sub/file.mp4", "sub\\file.mp4", "", "..", "/abs/file.mp4"):
        assert not is_safe_relative_path(bad_path)
        with pytest.raises(ValueError):
            resolve_node_local_path("/data/assets", bad_path)

    # Cross-OS mount_root resolution (POSIX & Windows on Linux/macOS host)
    assert resolve_node_local_path("/var/lib/vcat/managed_assets", "a1_1234.mp4") == "/var/lib/vcat/managed_assets/a1_1234.mp4"
    assert resolve_node_local_path(r"D:\vcat\managed_assets", "a1_1234.mp4") == r"D:\vcat\managed_assets\a1_1234.mp4"
    assert resolve_node_local_path(r"\\192.168.1.20\vcat_share\assets", "a1_1234.mp4") == r"\\192.168.1.20\vcat_share\assets\a1_1234.mp4"


def test_agent_media_server_upload_chunked_dedup_range_and_security(tmp_path: Path) -> None:
    mcp_srv, mcp_url, _ = start_mock_mcp_server()
    app = create_app(data_dir=tmp_path / "data")
    runner: VcatAgentRunner | None = None
    try:
        with TestClient(app) as client:
            _login_admin(client)
            client.put("/api/settings", json={"media_storage": {"upload_mode": "agent", "hot_standby_replicas": 1}})
            _, draft_id = _seed_approved_draft(client, "媒体服务安全测试")
            runner = _register_agent(client, tmp_path=tmp_path, name="agent-sec", mcp_url=mcp_url)
            base_url = f"http://127.0.0.1:{runner._actual_upload_port}"

            # 1. Request upload plan -> resolves to agent for video, server for cover
            cover_plan = client.post(
                "/api/assets/upload-plan",
                json={"draft_id": draft_id, "filename": "cover.png", "file_bytes": len(VALID_PNG)},
            )
            assert cover_plan.status_code == 200
            assert cover_plan.json()["resolved_mode"] == "server"

            plan_resp = client.post(
                "/api/assets/upload-plan",
                json={"draft_id": draft_id, "filename": "clip1.mp4", "file_bytes": len(VALID_MP4)},
            )
            assert plan_resp.status_code == 200, plan_resp.text
            plan = plan_resp.json()
            assert plan["resolved_mode"] == "agent"
            cand = plan["candidates"][0]

            with httpx.Client(trust_env=False, timeout=10.0) as hc:
                # 2. CORS + Private Network Access preflight
                opt = hc.options(f"{base_url}/agent-media/upload", headers={"Origin": "http://testserver"})
                assert opt.status_code == 204
                assert opt.headers.get("Access-Control-Allow-Private-Network") == "true"
                bad_opt = hc.options(f"{base_url}/agent-media/upload", headers={"Origin": "https://evil.example.com"})
                assert bad_opt.status_code == 403

                # 3. Ping & probe ticket enforcement
                assert hc.get(f"{base_url}/agent-media/ping", headers={"X-Probe-Ticket": "bad.ticket"}).status_code == 403
                ping_ok = hc.get(f"{base_url}/agent-media/ping", headers={"X-Probe-Ticket": cand["probe_ticket"]})
                assert ping_ok.status_code == 200
                assert ping_ok.json()["node_id"] == runner.node_id

                probe_ok = hc.post(f"{base_url}/agent-media/probe", headers={"X-Probe-Ticket": cand["probe_ticket"]}, content=b"x" * 65536)
                assert probe_ok.status_code == 200 and probe_ok.json()["bytes"] == 65536
                probe_big = hc.post(f"{base_url}/agent-media/probe", headers={"X-Probe-Ticket": cand["probe_ticket"]}, content=b"x" * (1024 * 1024 + 10))
                assert probe_big.status_code == 413

                # 4. Magic-byte rejection on spoofed mp4
                bad_magic = hc.post(
                    f"{base_url}/agent-media/upload",
                    headers={"X-Upload-Ticket": cand["upload_ticket"], "X-Filename": "fake.mp4"},
                    content=b"NOT_A_REAL_VIDEO_CONTENT" * 100,
                )
                assert bad_magic.status_code == 422

                # 5. Valid single-shot direct upload -> signed receipt
                up1 = hc.post(
                    f"{base_url}/agent-media/upload",
                    headers={"X-Upload-Ticket": cand["upload_ticket"], "X-Filename": quote("测试视频.mp4")},
                    content=VALID_MP4,
                )
                assert up1.status_code == 200, up1.text
                receipt1 = up1.json()
                assert receipt1["sha256"] == hashlib.sha256(VALID_MP4).hexdigest()
                assert receipt1["sig"]

                # Forged receipt rejected by backend /api/assets/commit
                forged = client.post(
                    "/api/assets/commit",
                    json={"asset_id": plan["asset_id"], "draft_id": draft_id, "receipts": [{**receipt1, "sha256": "f" * 64}]},
                )
                assert forged.status_code == 403

                # Valid commit creates asset + ready replica
                committed = client.post(
                    "/api/assets/commit",
                    json={
                        "asset_id": plan["asset_id"],
                        "draft_id": draft_id,
                        "receipts": [receipt1],
                        "observed_mbps": 88.5,
                        "endpoint_kind": "loopback",
                        "endpoint_url": base_url,
                        "client_network_key": plan["client_network_key"],
                    },
                )
                assert committed.status_code == 200, committed.text
                asset1 = committed.json()
                assert asset1["storage_mode"] == "agent"
                assert asset1["ready_replicas"] == 1
                assert not (app.state.data_dir / "assets" / asset1["id"]).exists()  # 0 video bytes stored on server!

                # Server /download returns 409 guidance for agent assets; /download-ticket returns valid read ticket
                assert client.get(f"/api/assets/{asset1['id']}/download").status_code == 409
                dl_tk = client.get(f"/api/assets/{asset1['id']}/download-ticket")
                assert dl_tk.status_code == 200, dl_tk.text
                read_ticket = dl_tk.json()["read_ticket"]

                # Full download + Range partial download from Agent directly
                dl_full = hc.get(f"{base_url}/agent-media/assets/{asset1['id']}", headers={"X-Read-Ticket": read_ticket})
                assert dl_full.status_code == 200 and dl_full.content == VALID_MP4
                dl_range = hc.get(
                    f"{base_url}/agent-media/assets/{asset1['id']}",
                    headers={"X-Read-Ticket": read_ticket, "Range": "bytes=0-31"},
                )
                assert dl_range.status_code == 206
                assert dl_range.content == VALID_MP4[:32]
                assert dl_range.headers.get("Content-Range") == f"bytes 0-31/{len(VALID_MP4)}"

                # 6. Chunked resumable upload of identical content -> hardlink dedup!
                plan2 = client.post(
                    "/api/assets/upload-plan",
                    json={"draft_id": draft_id, "filename": "clip1_dup.mp4", "file_bytes": len(VALID_MP4)},
                ).json()
                tk2 = plan2["candidates"][0]["upload_ticket"]
                chunks = [VALID_MP4[:2048], VALID_MP4[2048:5000], VALID_MP4[5000:]]
                receipt2 = None
                for idx, ch in enumerate(chunks):
                    r_ch = hc.post(
                        f"{base_url}/agent-media/upload",
                        headers={
                            "X-Upload-Ticket": tk2,
                            "X-Filename": "clip1_dup.mp4",
                            "X-Upload-Id": "chunked_up_001",
                            "X-Chunk-Index": str(idx),
                            "X-Total-Chunks": str(len(chunks)),
                        },
                        content=ch,
                    )
                    if idx < len(chunks) - 1:
                        assert r_ch.status_code == 202
                    else:
                        assert r_ch.status_code == 200, r_ch.text
                        receipt2 = r_ch.json()
                assert receipt2 is not None
                f1 = runner.asset_dir / receipt1["relative_path"]
                f2 = runner.asset_dir / receipt2["relative_path"]
                assert f1.is_file() and f2.is_file()
                assert f1.stat().st_ino == f2.stat().st_ino  # Same-SHA-256 hardlink dedup!
    finally:
        if runner:
            runner.stop_media_server()
        mcp_srv.shutdown()


def test_agent_media_server_tls_and_https_lan_forward_jump(tmp_path: Path) -> None:
    openssl_bin = shutil.which("openssl")
    assert openssl_bin, "openssl required for TLS unit test"
    cert_path = tmp_path / "agent.crt"
    key_path = tmp_path / "agent.key"
    subprocess.run(
        [
            openssl_bin,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1,DNS:localhost",
        ],
        check=True,
        capture_output=True,
    )

    mcp_srv, mcp_url, _ = start_mock_mcp_server()
    app = create_app(data_dir=tmp_path / "data")
    runners: list[VcatAgentRunner] = []
    try:
        with TestClient(app) as client:
            _login_admin(client)
            client.put("/api/settings", json={"media_storage": {"upload_mode": "agent", "hot_standby_replicas": 1}})
            _, draft_id = _seed_approved_draft(client, "TLS与跳板测试")

            # Agent A: local loopback HTTP jump host
            r_local = _register_agent(client, tmp_path=tmp_path, name="agent-local-jump", mcp_url=mcp_url)
            runners.append(r_local)
            # Agent B: TLS-enabled media server
            r_tls = _register_agent(
                client,
                tmp_path=tmp_path,
                name="agent-tls",
                mcp_url=mcp_url,
                upload_tls_cert=str(cert_path),
                upload_tls_key=str(key_path),
            )
            runners.append(r_tls)
            # Agent C: LAN HTTP target (reached via Agent A's loopback /agent-media/lan-forward)
            r_lan_http = _register_agent(client, tmp_path=tmp_path, name="agent-lan-target", mcp_url=mcp_url)
            runners.append(r_lan_http)

            plan = client.post(
                "/api/assets/upload-plan",
                json={
                    "draft_id": draft_id,
                    "filename": "tls_test.mp4",
                    "file_bytes": len(VALID_MP4),
                    "local_agent_node_id": r_local.node_id,
                    "page_scheme": "https",
                },
            ).json()
            assert plan["local_forwarder"]["node_id"] == r_local.node_id
            cand_tls = next(c for c in plan["candidates"] if c["node_id"] == r_tls.node_id)
            cand_lan = next(c for c in plan["candidates"] if c["node_id"] == r_lan_http.node_id)

            # 1. Direct HTTPS upload to TLS-enabled Agent B (strict CA verification!)
            with httpx.Client(verify=ssl.create_default_context(cafile=str(cert_path)), trust_env=False, timeout=10.0) as tls_hc:
                r_up = tls_hc.post(
                    f"https://127.0.0.1:{r_tls._actual_upload_port}/agent-media/upload",
                    headers={"X-Upload-Ticket": cand_tls["upload_ticket"], "X-Filename": "tls_test.mp4"},
                    content=VALID_MP4,
                )
                assert r_up.status_code == 200, r_up.text
                assert r_up.json()["node_id"] == r_tls.node_id

            # 2. HTTPS Mixed-Content bypass via loopback Agent A /agent-media/lan-forward -> LAN HTTP Agent C
            fwd_base = plan["local_forwarder"]["url"]
            target_lan_base = f"http://127.0.0.1:{r_lan_http._actual_upload_port}"
            with httpx.Client(trust_env=False, timeout=10.0) as hc:
                # Forwarded ping
                fp = hc.post(
                    f"{fwd_base}/agent-media/lan-forward-ping",
                    headers={
                        "X-Forward-Ticket": plan["local_forwarder"]["forward_ticket"],
                        "X-Target-Url": f"{target_lan_base}/agent-media/ping",
                        "X-Target-Probe-Ticket": cand_lan["probe_ticket"],
                    },
                )
                assert fp.status_code == 200 and fp.json()["node_id"] == r_lan_http.node_id

                # Forwarded upload returns Agent C's own signed receipt!
                fu = hc.post(
                    f"{fwd_base}/agent-media/lan-forward",
                    headers={
                        "X-Forward-Ticket": plan["local_forwarder"]["forward_ticket"],
                        "X-Target-Url": f"{target_lan_base}/agent-media/upload",
                        "X-Target-Upload-Ticket": cand_lan["upload_ticket"],
                        "X-Filename": "via_jump.mp4",
                    },
                    content=VALID_MP4,
                )
                assert fu.status_code == 200, fu.text
                receipt_c = fu.json()
                assert receipt_c["node_id"] == r_lan_http.node_id

            # Server verifies Agent C's receipt signature (proving Agent A could not forge it)
            com = client.post(
                "/api/assets/commit",
                json={"asset_id": plan["asset_id"], "draft_id": draft_id, "receipts": [receipt_c]},
            )
            assert com.status_code == 200, com.text
            assert com.json()["primary_node_id"] == r_lan_http.node_id
    finally:
        for r in runners:
            r.stop_media_server()
        mcp_srv.shutdown()


def test_lan_tier_priority_fast_path_cache_and_network_switch(tmp_path: Path) -> None:
    mcp_srv, mcp_url, _ = start_mock_mcp_server()
    app = create_app(data_dir=tmp_path / "data")
    runners: list[VcatAgentRunner] = []
    try:
        with TestClient(app) as client:
            _login_admin(client)
            client.put("/api/settings", json={"media_storage": {"upload_mode": "agent", "hot_standby_replicas": 1, "prefer_lan": True}})
            _, draft_id = _seed_approved_draft(client, "局域网优先级与路由缓存")

            r_lan = _register_agent(
                client,
                tmp_path=tmp_path,
                name="office-lan-node",
                mcp_url=mcp_url,
                lan_zone="office",
                upload_advertise_urls="lan|http://192.168.150.11:18900",
            )
            r_wan = _register_agent(
                client,
                tmp_path=tmp_path,
                name="cloud-wan-node",
                mcp_url=mcp_url,
                upload_advertise_urls="wan|https://203.0.113.50:18900",
            )
            runners.extend([r_lan, r_wan])

            # Set distinct egress IPs & baseline speeds (WAN faster baseline, but LAN must win on tier!)
            with app.state.Session() as db:
                n_lan = db.get(ExecutorNode, r_lan.node_id)
                n_wan = db.get(ExecutorNode, r_wan.node_id)
                assert n_lan and n_wan
                n_lan.egress_ip = "198.51.100.10"
                n_lan.network_profile_json = {**(n_lan.network_profile_json or {}), "default_speed_mbps": 40.0}
                n_wan.egress_ip = "203.0.113.50"
                n_wan.network_profile_json = {**(n_wan.network_profile_json or {}), "default_speed_mbps": 120.0}
                db.commit()

            # Client inside office LAN 192.168.150.55 -> office-lan-node MUST be Tier 1 and ranked #1
            p1 = client.post(
                "/api/assets/upload-plan",
                headers={"X-Forwarded-For": "192.168.150.55"},
                json={"draft_id": draft_id, "filename": "office.mp4", "file_bytes": len(VALID_MP4)},
            ).json()
            assert p1["candidates"][0]["node_id"] == r_lan.node_id
            assert p1["candidates"][0]["tier"] == 1
            assert p1["candidates"][1]["node_id"] == r_wan.node_id
            assert p1["candidates"][1]["tier"] == 2
            assert p1["fast_path_node_id"] is None

            # Upload & commit -> writes NetworkRouteCache for office subnet
            with httpx.Client(trust_env=False) as hc:
                up = hc.post(
                    f"http://127.0.0.1:{r_lan._actual_upload_port}/agent-media/upload",
                    headers={"X-Upload-Ticket": p1["candidates"][0]["upload_ticket"], "X-Filename": "office.mp4"},
                    content=VALID_MP4,
                )
                assert up.status_code == 200
            client.post(
                "/api/assets/commit",
                json={
                    "asset_id": p1["asset_id"],
                    "draft_id": draft_id,
                    "receipts": [up.json()],
                    "observed_mbps": 85.0,
                    "endpoint_kind": "lan_http",
                    "endpoint_url": "http://192.168.150.11:18900",
                    "client_network_key": p1["client_network_key"],
                },
            )

            # Second upload from SAME office network -> Fast Path HIT!
            p2 = client.post(
                "/api/assets/upload-plan",
                headers={"X-Forwarded-For": "192.168.150.55"},
                json={"draft_id": draft_id, "filename": "office2.mp4", "file_bytes": len(VALID_MP4)},
            ).json()
            assert p2["net_fingerprint"] == p1["net_fingerprint"]
            assert p2["fast_path_node_id"] == r_lan.node_id
            assert p2["candidates"][0]["fast_path_eligible"] is True

            # Client moves to home network 192.168.160.22 -> net_fingerprint changes, Fast Path MISS!
            p3 = client.post(
                "/api/assets/upload-plan",
                headers={"X-Forwarded-For": "192.168.160.22"},
                json={"draft_id": draft_id, "filename": "home.mp4", "file_bytes": len(VALID_MP4)},
            ).json()
            assert p3["net_fingerprint"] != p1["net_fingerprint"]
            assert p3["fast_path_node_id"] is None
    finally:
        for r in runners:
            r.stop_media_server()
        mcp_srv.shutdown()


def test_hot_standby_push_pull_unreachable_and_auto_heal(tmp_path: Path) -> None:
    mcp_srv, mcp_url, _ = start_mock_mcp_server()
    app = create_app(data_dir=tmp_path / "data")
    runners: list[VcatAgentRunner] = []
    try:
        with TestClient(app) as client:
            _login_admin(client)
            client.put("/api/settings", json={"media_storage": {"upload_mode": "agent", "hot_standby_replicas": 2}})
            _, draft_id = _seed_approved_draft(client, "多节点热备测试")

            r_a = _register_agent(client, tmp_path=tmp_path, name="node-a", mcp_url=mcp_url)
            r_b = _register_agent(client, tmp_path=tmp_path, name="node-b", mcp_url=mcp_url)
            runners.extend([r_a, r_b])
            url_a = f"http://127.0.0.1:{r_a._actual_upload_port}"
            url_b = f"http://127.0.0.1:{r_b._actual_upload_port}"

            # --- Sub-case A: Push replication (A -> B reachable) ---
            with app.state.Session() as db:
                db.add(NodeLinkMetric(id="lm-ab", src_node_id=r_a.node_id, dst_node_id=r_b.node_id, reachable=True, link_type="lan", best_url=url_b, rtt_ms=1.2, est_mbps=90.0))
                db.add(NodeLinkMetric(id="lm-ba", src_node_id=r_b.node_id, dst_node_id=r_a.node_id, reachable=False, link_type="none"))
                db.commit()

            p_push = client.post("/api/assets/upload-plan", json={"draft_id": draft_id, "filename": "push.mp4", "file_bytes": len(VALID_MP4)}).json()
            c_a = next(c for c in p_push["candidates"] if c["node_id"] == r_a.node_id)
            with httpx.Client(trust_env=False) as hc:
                rec_a = hc.post(f"{url_a}/agent-media/upload", headers={"X-Upload-Ticket": c_a["upload_ticket"], "X-Filename": "push.mp4"}, content=VALID_MP4).json()
            com_push = client.post("/api/assets/commit", json={"asset_id": p_push["asset_id"], "draft_id": draft_id, "receipts": [rec_a]}).json()
            assert com_push["replication_status"] == "syncing"

            # Commit already dispatches pending replication automatically -> A polls internal_push_replica -> pushes directly to B!
            app.state.media_storage.dispatch_pending_replications(limit=10)
            assert r_a.poll_once() is True

            assets_after = client.get("/api/assets").json()
            row_push = next(a for a in assets_after if a["id"] == p_push["asset_id"])
            assert row_push["ready_replicas"] == 2
            assert row_push["replication_status"] == "ready"
            assert not (app.state.data_dir / "assets" / p_push["asset_id"]).exists()  # Zero server bytes!

            # --- Sub-case B: Pull replication (A behind NAT, B can pull from A -> wait: A reachable from B, B behind NAT!) ---
            with app.state.Session() as db:
                lm_ab = db.get(NodeLinkMetric, "lm-ab")
                lm_ba = db.get(NodeLinkMetric, "lm-ba")
                assert lm_ab and lm_ba
                lm_ab.reachable = False
                lm_ab.best_url = None
                lm_ab.link_type = "none"
                lm_ba.reachable = True
                lm_ba.best_url = url_a
                lm_ba.link_type = "wan"
                lm_ba.rtt_ms = 25.0
                lm_ba.est_mbps = 40.0
                db.commit()

            p_pull = client.post("/api/assets/upload-plan", json={"draft_id": draft_id, "filename": "pull.mp4", "file_bytes": len(VALID_MP4_2)}).json()
            c_a2 = next(c for c in p_pull["candidates"] if c["node_id"] == r_a.node_id)
            with httpx.Client(trust_env=False) as hc:
                rec_a2 = hc.post(f"{url_a}/agent-media/upload", headers={"X-Upload-Ticket": c_a2["upload_ticket"], "X-Filename": "pull.mp4"}, content=VALID_MP4_2).json()
            client.post("/api/assets/commit", json={"asset_id": p_pull["asset_id"], "draft_id": draft_id, "receipts": [rec_a2]})
            app.state.media_storage.dispatch_pending_replications(limit=10)
            # B receives internal_pull_replica and pulls directly from A!
            assert r_b.poll_once() is True

            row_pull = next(a for a in client.get("/api/assets").json() if a["id"] == p_pull["asset_id"])
            assert row_pull["ready_replicas"] == 2
            assert row_pull["replication_status"] == "ready"
            assert r_b.peer_pull_downloads >= 1

            # --- Sub-case C: Double NAT unreachable -> zero server relay, status=unreachable_peer ---
            with app.state.Session() as db:
                lm_ab = db.get(NodeLinkMetric, "lm-ab")
                lm_ba = db.get(NodeLinkMetric, "lm-ba")
                assert lm_ab and lm_ba
                lm_ab.reachable = False
                lm_ba.reachable = False
                db.commit()

            p_unreach = client.post("/api/assets/upload-plan", json={"draft_id": draft_id, "filename": "dblnat.mp4", "file_bytes": len(VALID_MP4)}).json()
            c_a3 = next(c for c in p_unreach["candidates"] if c["node_id"] == r_a.node_id)
            with httpx.Client(trust_env=False) as hc:
                rec_a3 = hc.post(f"{url_a}/agent-media/upload", headers={"X-Upload-Ticket": c_a3["upload_ticket"], "X-Filename": "dblnat.mp4"}, content=VALID_MP4).json()
            com_u = client.post("/api/assets/commit", json={"asset_id": p_unreach["asset_id"], "draft_id": draft_id, "receipts": [rec_a3]}).json()
            assert com_u["ready_replicas"] == 1
            assert com_u["replication_status"] == "unreachable_peer"

            # --- Sub-case D: Auto-heal when a reachable node C comes online ---
            r_c = _register_agent(client, tmp_path=tmp_path, name="node-c", mcp_url=mcp_url)
            runners.append(r_c)
            url_c = f"http://127.0.0.1:{r_c._actual_upload_port}"
            with app.state.Session() as db:
                db.add(NodeLinkMetric(id="lm-ac", src_node_id=r_a.node_id, dst_node_id=r_c.node_id, reachable=True, link_type="lan", best_url=url_c, rtt_ms=1.0, est_mbps=95.0))
                db.commit()
            assert app.state.media_storage.auto_heal_under_replicated(limit=10) >= 1
            while r_a.poll_once():
                pass
            row_healed = next(a for a in client.get("/api/assets").json() if a["id"] == p_unreach["asset_id"])
            assert row_healed["ready_replicas"] == 2
            assert row_healed["replication_status"] == "ready"
    finally:
        for r in runners:
            r.stop_media_server()
        mcp_srv.shutdown()


def test_publish_and_draft_local_direct_e_cap_r_pre_push_and_waiting_wakeup(tmp_path: Path) -> None:
    mcp_srv_a, mcp_url_a, state_a = start_mock_mcp_server()
    mcp_srv_b, mcp_url_b, state_b = start_mock_mcp_server()
    mcp_srv_c, mcp_url_c, state_c = start_mock_mcp_server()
    # Node C has a unique Xiaohongshu account only on Node C
    state_c.accounts = [
        {"uid": "xhs_only_c", "platform": "XiaoHongShu", "platformName": "小红书", "nickname": "C节点专属小红书", "loginStatus": "登录有效", "fansTotal": 55}
    ]

    app = create_app(data_dir=tmp_path / "data")
    runners: list[VcatAgentRunner] = []
    stop_ev = threading.Event()
    try:
        with TestClient(app) as client:
            _login_admin(client)
            client.put(
                "/api/settings",
                json={
                    "executor": {"mode": "server_relay"},
                    "media_storage": {
                        "upload_mode": "agent",
                        "hot_standby_replicas": 1,
                        "prefer_local_replica_executor": True,
                    },
                },
            )
            ip_id, draft_id = _seed_approved_draft(client, "本地直传发布测试")

            r_a = _register_agent(client, tmp_path=tmp_path, name="pub-node-a", mcp_url=mcp_url_a)
            r_b = _register_agent(client, tmp_path=tmp_path, name="pub-node-b", mcp_url=mcp_url_b)
            r_c = _register_agent(client, tmp_path=tmp_path, name="pub-node-c", mcp_url=mcp_url_c)
            runners.extend([r_a, r_b, r_c])

            # Background agent poller thread so sync RPCs complete immediately
            bg_thread = _drain_agent_in_background(runners, stop_ev)

            # Sync accounts from all 3 nodes & bind to IP
            for r in runners:
                sr = client.post("/api/ops/accounts/sync", json={"node_id": r.node_id})
                assert sr.status_code == 200, sr.text
            accs = client.get("/api/ops/accounts").json()
            acc_dy_a = next(a for a in accs if a["node_id"] == r_a.node_id and a["vendor_uid"] == "dy_001")
            acc_dy_b = next(a for a in accs if a["node_id"] == r_b.node_id and a["vendor_uid"] == "dy_001")
            acc_xhs_c = next(a for a in accs if a["node_id"] == r_c.node_id and a["vendor_uid"] == "xhs_only_c")
            for a in (acc_dy_a, acc_dy_b, acc_xhs_c):
                client.patch(f"/api/ops/accounts/{a['id']}", json={"ip_id": ip_id})

            # Upload video ONLY to Node B (replica resides strictly on Node B)
            plan = client.post("/api/assets/upload-plan", json={"draft_id": draft_id, "filename": "local_pub.mp4", "file_bytes": len(VALID_MP4)}).json()
            cand_b = next(c for c in plan["candidates"] if c["node_id"] == r_b.node_id)
            with httpx.Client(trust_env=False) as hc:
                rec_b = hc.post(
                    f"http://127.0.0.1:{r_b._actual_upload_port}/agent-media/upload",
                    headers={"X-Upload-Ticket": cand_b["upload_ticket"], "X-Filename": "local_pub.mp4"},
                    content=VALID_MP4,
                ).json()
            asset = client.post("/api/assets/commit", json={"asset_id": plan["asset_id"], "draft_id": draft_id, "receipts": [rec_b]}).json()

            # 1. Dispatch draft using acc_dy_a (lives on Node A) -> E∩R MUST route to Node B (local replica hit!)
            sched1 = client.post(
                "/api/schedules",
                json={"draft_id": draft_id, "platform": "抖音", "account": acc_dy_a["nickname"], "planned_at": "2026-12-03T10:00:00+08:00"},
            ).json()
            assert "id" in sched1, sched1
            disp1 = client.post(
                f"/api/ops/schedules/{sched1['id']}/dispatch",
                json={"account_id": acc_dy_a["id"], "mode": "draft", "schedule_owner": "server"},
            )
            assert disp1.status_code == 200, disp1.text
            att1 = disp1.json()
            assert att1["state"] == "DRAFT_PUSHED"
            assert att1["node_id"] == r_b.node_id  # Routed to Node B (E ∩ R)!
            assert r_b.local_direct_hits >= 1
            assert r_b.server_pull_downloads == 0

            # Verify Mock MCP on Node B received real local absolute path inside managed_assets/
            draft_calls_b = [args for name, args in state_b.calls if name == "vcat_create_draft"]
            assert draft_calls_b
            passed_path = Path(draft_calls_b[-1]["videoPath"])
            assert passed_path.is_file()
            assert passed_path.resolve().is_relative_to(r_b.asset_dir.resolve())
            assert hashlib.sha256(passed_path.read_bytes()).hexdigest() == asset["hash"]

            # 2. Promote draft -> MUST hit Node B (same node holding draft!)
            promo = client.post(
                f"/api/ops/publish-tasks/{att1['id']}/publish-draft",
                json={"confirm": True, "schedule_owner": "server"},
            )
            assert promo.status_code == 200, promo.text
            assert any(name == "vcat_publish_draft" for name, _ in state_b.calls)

            # 3. Synchronous pre-push: acc_xhs_c ONLY exists on Node C (no replica). Link B->C reachable (Push only)
            with app.state.Session() as db:
                db.add(
                    NodeLinkMetric(
                        id="lm-bc",
                        src_node_id=r_b.node_id,
                        dst_node_id=r_c.node_id,
                        reachable=True,
                        link_type="lan",
                        best_url=f"http://127.0.0.1:{r_c._actual_upload_port}",
                        rtt_ms=1.0,
                        est_mbps=100.0,
                    )
                )
                db.add(NodeLinkMetric(id="lm-cb", src_node_id=r_c.node_id, dst_node_id=r_b.node_id, reachable=False, link_type="none"))
                db.commit()

            sched2 = client.post(
                "/api/schedules",
                json={"draft_id": draft_id, "platform": "小红书", "account": acc_xhs_c["nickname"], "planned_at": "2026-12-03T11:00:00+08:00"},
            ).json()
            assert "id" in sched2, sched2
            disp2 = client.post(
                f"/api/ops/schedules/{sched2['id']}/dispatch",
                json={"account_id": acc_xhs_c["id"], "mode": "draft", "schedule_owner": "server"},
            )
            assert disp2.status_code == 200, disp2.text
            assert disp2.json()["state"] == "DRAFT_PUSHED"
            assert disp2.json()["node_id"] == r_c.node_id
            draft_calls_c = [args for name, args in state_c.calls if name == "vcat_create_draft"]
            assert draft_calls_c and Path(draft_calls_c[-1]["videoPath"]).resolve().is_relative_to(r_c.asset_dir.resolve())
            assert r_c.server_pull_downloads == 0  # Zero server bytes even on cross-node pre-push!

            # 4. Source offline -> WAITING_MEDIA_SOURCE_ONLINE -> source back online -> scheduler auto-wakeup!
            _, draft_id_2 = _seed_approved_draft(client, "源离线唤醒测试")
            plan_w = client.post("/api/assets/upload-plan", json={"draft_id": draft_id_2, "filename": "wait.mp4", "file_bytes": len(VALID_MP4_2)}).json()
            cand_a_w = next(c for c in plan_w["candidates"] if c["node_id"] == r_a.node_id)
            with httpx.Client(trust_env=False) as hc:
                rec_a_w = hc.post(
                    f"http://127.0.0.1:{r_a._actual_upload_port}/agent-media/upload",
                    headers={"X-Upload-Ticket": cand_a_w["upload_ticket"], "X-Filename": "wait.mp4"},
                    content=VALID_MP4_2,
                ).json()
            client.post("/api/assets/commit", json={"asset_id": plan_w["asset_id"], "draft_id": draft_id_2, "receipts": [rec_a_w]})

            # Mark Node A offline in DB (only replica holder!)
            with app.state.Session() as db:
                na = db.get(ExecutorNode, r_a.node_id)
                assert na
                na.status = "offline"
                na.last_heartbeat_at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
                db.add(
                    NodeLinkMetric(
                        id="lm-ca",
                        src_node_id=r_c.node_id,
                        dst_node_id=r_a.node_id,
                        reachable=True,
                        link_type="lan",
                        best_url=f"http://127.0.0.1:{r_a._actual_upload_port}",
                        rtt_ms=1.0,
                        est_mbps=90.0,
                    )
                )
                db.commit()

            sched3 = client.post(
                "/api/schedules",
                json={"draft_id": draft_id_2, "platform": "小红书", "account": acc_xhs_c["nickname"], "planned_at": "2026-12-03T12:00:00+08:00"},
            ).json()
            assert "id" in sched3, sched3
            disp3 = client.post(
                f"/api/ops/schedules/{sched3['id']}/dispatch",
                json={"account_id": acc_xhs_c["id"], "mode": "draft", "schedule_owner": "server"},
            )
            assert disp3.status_code == 200, disp3.text
            att3 = disp3.json()
            assert att3["state"] == "WAITING_MEDIA_SOURCE_ONLINE"

            # Node A comes back online -> scheduler run_once wakes WAITING_MEDIA_SOURCE_ONLINE and completes draft!
            r_a.heartbeat_once()
            assert run_publish_scheduler_once(app) is True
            with app.state.Session() as db:
                refreshed = db.get(PublishAttempt, att3["id"])
                assert refreshed and refreshed.state == "DRAFT_PUSHED"

            stop_ev.set()
            bg_thread.join(timeout=3.0)
    finally:
        stop_ev.set()
        for r in runners:
            r.stop_media_server()
        mcp_srv_a.shutdown()
        mcp_srv_b.shutdown()
        mcp_srv_c.shutdown()


def test_managed_assets_immune_to_7day_cache_cleanup_and_gc_lifecycle(tmp_path: Path) -> None:
    mcp_srv, mcp_url, _ = start_mock_mcp_server()
    app = create_app(data_dir=tmp_path / "data")
    runner: VcatAgentRunner | None = None
    try:
        with TestClient(app) as client:
            _login_admin(client)
            client.put("/api/settings", json={"media_storage": {"upload_mode": "agent", "hot_standby_replicas": 1}})
            _, draft_id = _seed_approved_draft(client, "GC与7天隔离测试")
            runner = _register_agent(client, tmp_path=tmp_path, name="agent-gc", mcp_url=mcp_url)

            # Upload managed asset
            plan = client.post("/api/assets/upload-plan", json={"draft_id": draft_id, "filename": "gc_test.mp4", "file_bytes": len(VALID_MP4)}).json()
            cand = plan["candidates"][0]
            with httpx.Client(trust_env=False) as hc:
                rec = hc.post(
                    f"http://127.0.0.1:{runner._actual_upload_port}/agent-media/upload",
                    headers={"X-Upload-Ticket": cand["upload_ticket"], "X-Filename": "gc_test.mp4"},
                    content=VALID_MP4,
                ).json()
            asset = client.post("/api/assets/commit", json={"asset_id": plan["asset_id"], "draft_id": draft_id, "receipts": [rec]}).json()

            managed_file = runner.asset_dir / rec["relative_path"]
            assert managed_file.is_file()

            # Create an old file in media_cache/ and age BOTH files by 10 days
            old_cache_file = runner.cache_dir / "old_cached.mp4"
            old_cache_file.write_bytes(b"old")
            old_ts = time.time() - 10 * 86400
            os.utime(old_cache_file, (old_ts, old_ts))
            os.utime(managed_file, (old_ts, old_ts))

            # 7-day cache cleanup removes media_cache/ ONLY; managed_assets/ MUST stay untouched!
            removed = cleanup_media_cache(runner.cache_dir, ttl_days=7.0)
            assert removed == 1
            assert not old_cache_file.exists()
            assert managed_file.is_file()

            # Delete asset in control plane -> marks replica pending_delete
            del_r = client.delete(f"/api/assets/{asset['id']}")
            assert del_r.status_code == 200

            # Heartbeat 1: receives gc_tasks & deletes physical file on disk
            hb1 = runner.heartbeat_once()
            assert len(hb1["gc_tasks"]) == 1
            assert not managed_file.exists()

            # Heartbeat 2: sends gc_deleted_replicas ack -> DB marks replica deleted
            hb2 = runner.heartbeat_once()
            assert hb2["gc_tasks"] == []
            with app.state.Session() as db:
                reps = list(db.scalars(select(AssetReplica).where(AssetReplica.asset_id == asset["id"])))
                assert reps and all(r.status == "deleted" for r in reps)
    finally:
        if runner:
            runner.stop_media_server()
        mcp_srv.shutdown()
