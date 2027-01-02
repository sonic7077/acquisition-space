from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
from typing import Any

import httpx
import pytest


def _make_versioned_agent_bytes(version: str) -> tuple[bytes, str]:
    """Create a valid self-contained vcat_agent.py variant stamped with `version`."""
    from backend.app.operations.agent_installer import CURRENT_AGENT_VERSION, read_current_agent_script

    base_bytes, _ = read_current_agent_script()
    text = base_bytes.decode("utf-8")
    marker = f'AGENT_VERSION = "{CURRENT_AGENT_VERSION}"'
    assert marker in text
    stamped = text.replace(marker, f'AGENT_VERSION = "{version}"', 1)
    raw = stamped.encode("utf-8")
    return raw, hashlib.sha256(raw).hexdigest()


class _MockEnvServer:
    """Lightweight loopback mock acquisition-space server with configurable expected agent version."""

    def __init__(self, *, env_name: str, expected_version: str, script_bytes: bytes, script_sha: str) -> None:
        self.env_name = env_name
        self.expected_version = expected_version
        self.script_bytes = script_bytes
        self.script_sha = script_sha
        self.pair_owners: dict[str, str] = {}
        self.registered_nodes: dict[str, dict[str, Any]] = {}
        self.heartbeats: list[dict[str, Any]] = []
        self._counter = 0
        self._lock = threading.Lock()
        self._srv = self._start()
        self.port = int(self._srv.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"

    def issue_pair_code(self, owner_user_id: str) -> str:
        code = f"pair_{self.env_name}_{owner_user_id}_{len(self.pair_owners) + 1}"
        self.pair_owners[code] = owner_user_id
        return code

    def set_version(self, expected_version: str, script_bytes: bytes, script_sha: str) -> None:
        self.expected_version = expected_version
        self.script_bytes = script_bytes
        self.script_sha = script_sha

    def _start(self) -> ThreadingHTTPServer:
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                if self.path == "/internal/agents/package":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/x-python; charset=utf-8")
                    self.send_header("X-Agent-Version", mock.expected_version)
                    self.send_header("X-Package-Sha256", mock.script_sha)
                    self.send_header("Content-Length", str(len(mock.script_bytes)))
                    self.end_headers()
                    self.wfile.write(mock.script_bytes)
                    return
                self._send(404, {"detail": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                body = json.loads(raw.decode("utf-8")) if raw else {}

                if self.path == "/internal/agents/register":
                    code = str(body.get("pair_code") or "")
                    owner = mock.pair_owners.get(code)
                    if not owner:
                        self._send(401, {"detail": "invalid pair code"})
                        return
                    with mock._lock:
                        mock._counter += 1
                        nid = f"node_{mock.env_name}_{owner}_{mock._counter}"
                        sec = f"vcat_node_{mock.env_name}_{owner}_{mock._counter}"
                        rec = {
                            "node_id": nid,
                            "node_secret": sec,
                            "owner_user_id": owner,
                            "node_name": body.get("node_name") or f"{mock.env_name}-{owner}",
                        }
                        mock.registered_nodes[sec] = rec
                    self._send(
                        200,
                        {
                            **rec,
                            "node_scope": "client_local",
                            "machine_id": body.get("machine_id"),
                            "is_default": True,
                            "reused": False,
                            "expected_agent_version": mock.expected_version,
                            "package_sha256": mock.script_sha,
                        },
                    )
                    return

                auth = (self.headers.get("Authorization") or "").replace("Bearer ", "").strip()
                node = mock.registered_nodes.get(auth)
                if not node:
                    self._send(401, {"detail": "unauthorized"})
                    return

                if self.path == "/internal/agents/heartbeat":
                    with mock._lock:
                        mock.heartbeats.append(
                            {
                                "node_id": node["node_id"],
                                "owner_user_id": node["owner_user_id"],
                                "agent_version": (body.get("capabilities") or {}).get("agent_version"),
                            }
                        )
                    self._send(
                        200,
                        {
                            "ok": True,
                            "node_id": node["node_id"],
                            "node_name": node["node_name"],
                            "owner_user_id": node["owner_user_id"],
                            "status": "online",
                            "expected_agent_version": mock.expected_version,
                            "package_sha256": mock.script_sha,
                        },
                    )
                    return

                if self.path.startswith("/internal/agents/poll"):
                    self._send(200, {"command": None})
                    return

                self._send(404, {"detail": "not found"})

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv

    def close(self) -> None:
        try:
            self._srv.shutdown()
            self._srv.server_close()
        except Exception:
            pass


def test_multi_env_same_version_shares_worker_and_different_version_isolates_and_converges(tmp_path: Path, monkeypatch):
    """T1 + T2 + T3: Same version shares 1 Worker; different versions isolate into separate Workers; convergence merges back to 1."""
    monkeypatch.setenv("ACQ_SKIP_USER_ENV", "1")
    monkeypatch.setenv("ACQ_SKIP_AUTO_PIP", "1")

    from executor.shell_supervisor import ShellSupervisor

    v38_bytes, v38_sha = _make_versioned_agent_bytes("3.8.9")
    v39_bytes, v39_sha = _make_versioned_agent_bytes("3.9.0")

    prod_srv = _MockEnvServer(env_name="prod", expected_version="3.8.9", script_bytes=v38_bytes, script_sha=v38_sha)
    test_srv = _MockEnvServer(env_name="test", expected_version="3.8.9", script_bytes=v38_bytes, script_sha=v38_sha)

    sup = ShellSupervisor(
        root_dir=tmp_path / "shell_root",
        gateway_port=0,
        use_subprocess_workers=True,
        poll_wait=0.0,
    )
    try:
        gw_port = sup.start(acquire_lock=True)
        gw_base = f"http://127.0.0.1:{gw_port}"

        # T1: Pair prod (3.8.9) and test (3.8.9, same SHA) -> MUST share 1 single Worker subprocess
        with httpx.Client(timeout=15.0, trust_env=False) as c:
            r_prod = c.post(
                f"{gw_base}/local/pair",
                headers={"Origin": prod_srv.base_url},
                json={
                    "server_url": prod_srv.base_url,
                    "pair_code": prod_srv.issue_pair_code("user_niekun"),
                    "node_name": "niekun-prod",
                },
            )
            assert r_prod.status_code == 200, r_prod.text
            prod_data = r_prod.json()
            assert prod_data["agent_version"] == "3.8.9"

            # Before test is paired, querying /health from test Origin must report paired=False (not port conflict!)
            h_test_unpaired = c.get(
                f"{gw_base}/health",
                params={"user_id": "user_niekun"},
                headers={"Origin": test_srv.base_url},
            ).json()
            assert h_test_unpaired["gateway_mode"] == "multi_profile"
            assert h_test_unpaired["paired"] is False
            assert h_test_unpaired["server_url"] is None
            assert h_test_unpaired["other_profiles_count"] == 1

            r_test = c.post(
                f"{gw_base}/local/pair",
                headers={"Origin": test_srv.base_url},
                json={
                    "server_url": test_srv.base_url,
                    "pair_code": test_srv.issue_pair_code("user_niekun"),
                    "node_name": "niekun-test",
                },
            )
            assert r_test.status_code == 200, r_test.text
            test_data = r_test.json()
            assert test_data["agent_version"] == "3.8.9"

            workers_t1 = sup.list_workers()
            assert len(workers_t1) == 1, f"Same version should share 1 worker, got: {workers_t1}"
            assert workers_t1[0]["version"] == "3.8.9"
            assert len(workers_t1[0]["mounted_profiles"]) == 2
            shared_pid_38 = workers_t1[0]["pid"]

            # T2: Test upgrades to 3.9.0 while prod stays on 3.8.9 -> MUST split into 2 separate OS Workers!
            test_srv.set_version("3.9.0", v39_bytes, v39_sha)
            mig_test = sup.migrate_profile(
                test_data["profile_id"],
                version="3.9.0",
                sha256=v39_sha,
            )
            assert mig_test["ok"] is True

            workers_t2 = sup.list_workers()
            assert len(workers_t2) == 2, f"Different versions must run 2 isolated workers, got: {workers_t2}"
            by_ver = {w["version"]: w for w in workers_t2}
            assert set(by_ver.keys()) == {"3.8.9", "3.9.0"}
            assert by_ver["3.8.9"]["pid"] == shared_pid_38  # Prod worker untouched!
            assert by_ver["3.9.0"]["pid"] != shared_pid_38
            pid_39 = by_ver["3.9.0"]["pid"]

            h_prod = c.get(
                f"{gw_base}/health",
                params={"user_id": "user_niekun"},
                headers={"Origin": prod_srv.base_url},
            ).json()
            h_test = c.get(
                f"{gw_base}/health",
                params={"user_id": "user_niekun"},
                headers={"Origin": test_srv.base_url},
            ).json()
            assert h_prod["paired"] is True and h_prod["agent_version"] == "3.8.9"
            assert h_prod["node_id"] == prod_data["node_id"]
            assert h_test["paired"] is True and h_test["agent_version"] == "3.9.0"
            assert h_test["node_id"] == test_data["node_id"]

            # T3: Prod upgrades to 3.9.0 (same SHA as test) -> merges into test's existing 3.9.0 Worker; old 3.8.9 exits!
            prod_srv.set_version("3.9.0", v39_bytes, v39_sha)
            mig_prod = sup.migrate_profile(
                prod_data["profile_id"],
                version="3.9.0",
                sha256=v39_sha,
            )
            assert mig_prod["ok"] is True

            workers_t3 = sup.list_workers()
            assert len(workers_t3) == 1, f"Converged versions should merge back to 1 worker, got: {workers_t3}"
            assert workers_t3[0]["version"] == "3.9.0"
            assert workers_t3[0]["pid"] == pid_39
            assert len(workers_t3[0]["mounted_profiles"]) == 2
    finally:
        sup.stop()
        prod_srv.close()
        test_srv.close()


def test_multi_account_same_server_isolation_and_legacy_migration(tmp_path: Path, monkeypatch):
    """T4 + T5: Multiple accounts on the same server coexist without overwriting; legacy single-slot dir auto-migrates."""
    monkeypatch.setenv("ACQ_SKIP_USER_ENV", "1")
    monkeypatch.setenv("ACQ_SKIP_AUTO_PIP", "1")

    from executor.shell_supervisor import ShellSupervisor

    v39_bytes, v39_sha = _make_versioned_agent_bytes("3.9.0")
    srv = _MockEnvServer(env_name="prod", expected_version="3.9.0", script_bytes=v39_bytes, script_sha=v39_sha)

    # Pre-seed legacy single-slot files to verify automatic migration
    root = tmp_path / "legacy_root"
    root.mkdir(parents=True, exist_ok=True)
    (root / "vcat_agent.env").write_text(
        f"VCAT_SERVER_URL={srv.base_url}\nVCAT_MCP_TOKEN=legacy-mcp-secret-123\nVCAT_NODE_NAME=legacy-node\n",
        encoding="utf-8",
    )
    (root / "node_credentials.json").write_text(
        json.dumps(
            {
                "node_id": "legacy_node_id",
                "node_secret": "legacy_secret_value",
                "node_name": "legacy-node",
                "owner_user_id": "user_legacy",
            }
        ),
        encoding="utf-8",
    )

    sup = ShellSupervisor(
        root_dir=root,
        gateway_port=0,
        use_subprocess_workers=False,
        poll_wait=0.0,
    )
    try:
        # Legacy migration assertions
        assert not (root / "node_credentials.json").exists()
        assert (root / "node_credentials.json.migrated.bak").is_file()
        assert sup.mcp_token == "legacy-mcp-secret-123"
        assert (root / "shared" / "mcp.env").is_file()
        assert len(sup.list_profiles()) == 1

        gw_port = sup.start(acquire_lock=True)
        gw_base = f"http://127.0.0.1:{gw_port}"

        with httpx.Client(timeout=15.0, trust_env=False) as c:
            ra = c.post(
                f"{gw_base}/local/pair",
                headers={"Origin": srv.base_url},
                json={
                    "server_url": srv.base_url,
                    "pair_code": srv.issue_pair_code("user_a"),
                    "node_name": "mac-user-a",
                },
            ).json()
            rb = c.post(
                f"{gw_base}/local/pair",
                headers={"Origin": srv.base_url},
                json={
                    "server_url": srv.base_url,
                    "pair_code": srv.issue_pair_code("user_b"),
                    "node_name": "mac-user-b",
                },
            ).json()

            assert ra["profile_id"] != rb["profile_id"]
            assert ra["node_id"] != rb["node_id"]

            ha = c.get(f"{gw_base}/health", params={"user_id": "user_a"}, headers={"Origin": srv.base_url}).json()
            hb = c.get(f"{gw_base}/health", params={"user_id": "user_b"}, headers={"Origin": srv.base_url}).json()
            hc = c.get(f"{gw_base}/health", params={"user_id": "user_c"}, headers={"Origin": srv.base_url}).json()

            assert ha["paired"] is True and ha["node_id"] == ra["node_id"] and ha["owner_user_id"] == "user_a"
            assert hb["paired"] is True and hb["node_id"] == rb["node_id"] and hb["owner_user_id"] == "user_b"
            assert hc["paired"] is False and hc["node_id"] is None and hc["other_profiles_count"] >= 2

            # Shared MCP token update broadcasts cleanly across profiles
            r_tok = c.post(
                f"{gw_base}/local/repair",
                headers={"Origin": srv.base_url},
                json={"action": "update_mcp_token", "mcp_token": "updated-shared-token-999", "user_id": "user_a"},
            )
            assert r_tok.status_code == 200
            assert sup.mcp_token == "updated-shared-token-999"

            # Unbinding user_a leaves user_b intact
            r_unbind = c.post(
                f"{gw_base}/local/repair",
                headers={"Origin": srv.base_url},
                json={"action": "unbind_profile", "user_id": "user_a"},
            )
            assert r_unbind.status_code == 200
            ha2 = c.get(f"{gw_base}/health", params={"user_id": "user_a"}, headers={"Origin": srv.base_url}).json()
            hb2 = c.get(f"{gw_base}/health", params={"user_id": "user_b"}, headers={"Origin": srv.base_url}).json()
            assert ha2["paired"] is False
            assert hb2["paired"] is True and hb2["node_id"] == rb["node_id"]
    finally:
        sup.stop()
        srv.close()


def test_backend_version_meta_write_lock_and_packaging_guards(tmp_path: Path):
    """T6: Verify backend package meta, version_ahead helper, write lock classification, and packaging safety."""
    from backend.app.operations.agent_installer import (
        CURRENT_AGENT_VERSION,
        get_current_agent_package_meta,
        is_agent_version_ahead,
        is_agent_version_outdated,
    )
    from executor.vcat_agent import _is_vcat_write_tool, _shared_vcat_write_lock

    meta = get_current_agent_package_meta()
    assert meta["version"] == CURRENT_AGENT_VERSION == "3.11.2"
    assert len(meta["sha256"]) == 64

    assert is_agent_version_outdated("3.8.0") is True
    assert is_agent_version_outdated("3.9.0") is True
    assert is_agent_version_outdated("3.10.0") is True
    assert is_agent_version_outdated("3.11.2") is False
    assert is_agent_version_ahead("3.11.2") is False
    assert is_agent_version_ahead("4.0.0") is True

    assert _is_vcat_write_tool("vcat_list_accounts") is False
    assert _is_vcat_write_tool("vcat_get_overview") is False
    assert _is_vcat_write_tool("vcat_create_publish_task") is True
    assert _is_vcat_write_tool("vcat_reply_comment") is True

    lock_file = tmp_path / "shared" / "vcat_write.lock"
    with _shared_vcat_write_lock(lock_file):
        assert lock_file.is_file()

    repo_root = Path(__file__).resolve().parents[2]
    macos_sh = (repo_root / "executor" / "packaging" / "build_macos.sh").read_text(encoding="utf-8")
    assert '--hidden-import "shell_supervisor"' in macos_sh
    assert 'pkill -f "vcat_agent.py"' not in macos_sh
    win_ps1 = (repo_root / "executor" / "packaging" / "build_windows.ps1").read_text(encoding="utf-8")
    assert '--hidden-import "shell_supervisor"' in win_ps1
