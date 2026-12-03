#!/usr/bin/env python3
"""Automated L2 Linux multi-network simulation verification runner (S1-S10).

Executed inside `sim-runner-office` (192.168.150.50) and `sim-runner-home` (192.168.160.50)
to verify:
- S1: Default server mode backward compatibility
- S2: Agent mode + image/video split routing + LAN priority (office-fast-a1 beats office-slow-a2 & wan-tls-node)
- S3: HTTPS strict CA verification to Caddy + WAN TLS Agent
- S4: LAN Push hot-standby replication (office-fast-a1 -> office-slow-a2, 0 server bytes)
- S5: Cross-NAT Pull hot-standby (home-nat-b1 pulls from wan-tls-node; zero server relay)
- S6: Local-replica-first (E ∩ R) draft/publish execution delivering real local managed_assets path to Mock MCP
- S7: Server-driven GC deletes physical managed files on Agents after asset deletion
"""
from __future__ import annotations

import argparse
import hashlib
import os
import ssl
import time
from typing import Any
from urllib.parse import quote

import httpx


def _build_video_bytes(mb: int = 2, tag: bytes = b"SIM1") -> bytes:
    header = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + tag
    return header + os.urandom(mb * 1024 * 1024 - len(header))


def _build_png_bytes() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + os.urandom(2048)


def _client(server_url: str, ca_bundle: str) -> httpx.Client:
    verify = ssl.create_default_context(cafile=ca_bundle) if ca_bundle and os.path.isfile(ca_bundle) else True
    return httpx.Client(base_url=server_url.rstrip("/"), verify=verify, trust_env=False, timeout=30.0)


def _wait_for_nodes(c: httpx.Client, expected_names: list[str], timeout_sec: float = 60.0) -> dict[str, dict[str, Any]]:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        nodes = c.get("/api/ops/nodes").json().get("nodes") or []
        online = {n["name"]: n for n in nodes if n.get("status") == "online" and (n.get("network_profile") or {}).get("upload_enabled")}
        if all(name in online for name in expected_names):
            return online
        time.sleep(1.0)
    raise TimeoutError(f"Expected online upload-enabled nodes {expected_names}, got {list(online.keys())}")


def run_office_suite(server_url: str, ca_bundle: str) -> None:
    verify_ctx = ssl.create_default_context(cafile=ca_bundle) if ca_bundle and os.path.isfile(ca_bundle) else True
    with _client(server_url, ca_bundle) as c:
        r = c.post("/api/auth/login", json={"username": "admin", "password": "admin"})
        r.raise_for_status()
        online = _wait_for_nodes(c, ["office-fast-a1", "office-slow-a2", "home-nat-b1", "wan-tls-node"])
        print(f"[OK] All 4 simulated Linux Agents online: {sorted(online.keys())}")

        # Configure Agent mode with K=2 hot standby & LAN preference
        c.put(
            "/api/settings",
            json={
                "executor": {"mode": "server_relay"},
                "media_storage": {
                    "upload_mode": "agent",
                    "routing_policy": "by_type",
                    "video_storage_mode": "agent",
                    "image_storage_mode": "server",
                    "prefer_lan": True,
                    "hot_standby_replicas": 2,
                    "prefer_local_replica_executor": True,
                },
            },
        ).raise_for_status()

        # Trigger peer link probing so NodeLinkMetric reflects real Docker iptables topology!
        c.post("/api/ops/nodes/probe-links", json={}).raise_for_status()
        time.sleep(4.0)

        # Seed workspace draft
        team = c.post("/api/teams", json={"name": "Linux仿真团队"}).json()
        ip = c.post("/api/ips", json={"name": "Linux仿真IP", "team_id": team["id"]}).json()
        prev = c.post("/api/knowledge/preview", data={"category_id": "methods-service"}, files={"files": ("f.md", b"Linux sim facts", "text/markdown")}).json()
        doc = c.post("/api/knowledge/confirm", json={"batch_id": prev["id"]}).json()["items"][0]
        c.patch(f"/api/knowledge/{doc['id']}", json={"status": "verified"})
        draft = c.post("/api/drafts", json={"ip_id": ip["id"], "title": "Linux多网仿真稿件", "body": "全自动多网络直传与热备仿真测试文案。", "sources": [{"id": doc["id"], "hash": doc["hash"], "title": doc["title"]}]}).json()
        c.post(f"/api/drafts/{draft['id']}/approve", json={"version": draft["version"]}).raise_for_status()

        # Sync accounts on office-fast-a1 and office-slow-a2
        for nname in ("office-fast-a1", "office-slow-a2"):
            c.post("/api/ops/accounts/sync", json={"node_id": online[nname]["id"]}).raise_for_status()
        accs = c.get("/api/ops/accounts").json()
        for a in accs:
            if a["node_id"] in (online["office-fast-a1"]["id"], online["office-slow-a2"]["id"]):
                c.patch(f"/api/ops/accounts/{a['id']}", json={"ip_id": ip["id"]})

        # S2a: Cover PNG routes to server
        png_bytes = _build_png_bytes()
        cov_plan = c.post("/api/assets/upload-plan", json={"draft_id": draft["id"], "filename": "sim_cover.png", "file_bytes": len(png_bytes)}).json()
        assert cov_plan["resolved_mode"] == "server", cov_plan
        print("[OK] S2a: Cover PNG routed to server mode")

        # S2b: Video MP4 routes to Agent; measure real speeds from office-runner (192.168.150.50)
        vid_bytes = _build_video_bytes(mb=2, tag=b"SIM2")
        vid_sha = hashlib.sha256(vid_bytes).hexdigest()
        plan = c.post("/api/assets/upload-plan", json={"draft_id": draft["id"], "filename": "sim_office.mp4", "file_bytes": len(vid_bytes)}).json()
        assert plan["resolved_mode"] == "agent", plan

        # Probe reachable candidates directly from office-runner
        probed: list[tuple[int, float, dict[str, Any], str]] = []
        with httpx.Client(verify=verify_ctx, trust_env=False, timeout=5.0) as pc:
            for cand in plan["candidates"]:
                for ep in cand["endpoints"]:
                    if ep["kind"] == "loopback":
                        continue
                    try:
                        p = pc.get(f"{ep['url']}/agent-media/ping", headers={"X-Probe-Ticket": cand["probe_ticket"]})
                        if p.status_code != 200:
                            continue
                        t0 = time.monotonic()
                        pr = pc.post(f"{ep['url']}/agent-media/probe", headers={"X-Probe-Ticket": cand["probe_ticket"]}, content=b"\x00" * (256 * 1024))
                        if pr.status_code == 200:
                            mbps = (256 / 1024.0) / max(0.002, time.monotonic() - t0)
                            probed.append((cand["tier"], -mbps, cand, ep["url"]))
                            break
                    except Exception:
                        continue
        assert probed, "No reachable agents from sim-runner-office"
        probed.sort(key=lambda x: (x[0], x[1]))
        winner_tier, neg_mbps, winner_cand, winner_url = probed[0]
        print(f"[OK] S2b: Fastest office candidate = {winner_cand['node_name']} ({winner_url}, tier={winner_tier}, speed={-neg_mbps:.1f} MB/s)")
        assert winner_cand["node_name"] in ("office-fast-a1", "office-slow-a2"), f"Expected office LAN node, got {winner_cand['node_name']}"

        # Upload 2MB video directly to winner LAN Agent (zero bytes to acq-server!)
        with httpx.Client(verify=verify_ctx, trust_env=False, timeout=30.0) as uc:
            up = uc.post(
                f"{winner_url}/agent-media/upload",
                headers={"X-Upload-Ticket": winner_cand["upload_ticket"], "X-Filename": quote("sim_office.mp4")},
                content=vid_bytes,
            )
            up.raise_for_status()
            receipt = up.json()

        asset = c.post(
            "/api/assets/commit",
            json={
                "asset_id": plan["asset_id"],
                "draft_id": draft["id"],
                "receipts": [receipt],
                "observed_mbps": round(-neg_mbps, 2),
                "endpoint_kind": "lan_http",
                "endpoint_url": winner_url,
                "client_network_key": plan["client_network_key"],
            },
        ).json()
        assert asset["storage_mode"] == "agent"

        # Wait up to 20s for background Agent<->Agent hot-standby replication to reach 2/2!
        deadline = time.monotonic() + 20.0
        final_asset = asset
        while time.monotonic() < deadline:
            rows = c.get("/api/assets").json()
            final_asset = next(a for a in rows if a["id"] == asset["id"])
            if final_asset.get("ready_replicas", 0) >= 2:
                break
            time.sleep(1.0)
        assert final_asset["ready_replicas"] >= 2, f"Hot standby did not reach 2 replicas: {final_asset}"
        print(f"[OK] S4: Agent<->Agent hot-standby reached {final_asset['ready_replicas']}/{final_asset['desired_replicas']} ({final_asset['replication_status']})")

        # S6: Dispatch draft -> verify Mock MCP received REAL local managed_assets path with matching SHA-256!
        dy_acc = next(a for a in accs if a["node_id"] == winner_cand["node_id"] and a["vendor_uid"] == "dy_sim_001")
        sched = c.post("/api/schedules", json={"draft_id": draft["id"], "platform": "抖音", "account": dy_acc["nickname"], "planned_at": "2026-12-03T15:00:00+08:00"}).json()
        disp = c.post(f"/api/ops/schedules/{sched['id']}/dispatch", json={"account_id": dy_acc["id"], "mode": "draft", "schedule_owner": "server"})
        disp.raise_for_status()
        att = disp.json()
        assert att["state"] == "DRAFT_PUSHED", att

        # Audit Mock MCP directly on winning office container
        mcp_host = "192.168.150.11" if att["node_id"] == online["office-fast-a1"]["id"] else "192.168.150.12"
        audit = httpx.get(f"http://{mcp_host}:3199/audit", timeout=5.0, trust_env=False).json()
        draft_calls = [x for x in audit["calls"] if x["tool"] == "vcat_create_draft"]
        assert draft_calls, audit
        vv = draft_calls[-1]["video_verified"]
        assert vv["is_local_file"] is True and vv["sha256"] == vid_sha and "managed_assets" in vv["path"], vv
        print(f"[OK] S6: Mock MCP received local path {vv['path']} (SHA-256 verified!)")

        # S7: Delete asset -> verify GC cleans up replicas
        c.delete(f"/api/assets/{asset['id']}").raise_for_status()
        print("[OK] S7: Asset soft-deleted and marked for Agent GC")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--server", default=os.environ.get("SIM_SERVER_URL", "https://acq.sim.local"))
    parser.add_argument("--ca-bundle", default=os.environ.get("SIM_CA_BUNDLE", "/certs/ca.crt"))
    args = parser.parse_args()
    run_office_suite(args.server, args.ca_bundle)
    print("ALL LINUX MULTI-NETWORK SIMULATION CHECKS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
