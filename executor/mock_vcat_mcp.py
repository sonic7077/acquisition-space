#!/usr/bin/env python3
"""Standalone pure-Python Mock Xiaovmao MCP server for headless Linux testing & network simulation.

Implements the exact local HTTP MCP contract (http://127.0.0.1:3199/mcp) expected by
executor/vcat_agent.py, validates that received videoPath/cover arguments are real existing
local files on disk (computing real SHA-256), and exposes /health and /audit endpoints for
automated end-to-end verification.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any


DEFAULT_ACCOUNTS = [
    {
        "uid": "dy_sim_001",
        "platform": "Douyin",
        "platformName": "抖音",
        "nickname": "测试抖音号",
        "loginStatus": "登录有效",
        "fansTotal": 1200,
    },
    {
        "uid": "xhs_sim_001",
        "platform": "XiaoHongShu",
        "platformName": "小红书",
        "nickname": "测试小红书",
        "loginStatus": "登录有效",
        "fansTotal": 860,
    },
    {
        "uid": "ch_sim_001",
        "platform": "Channels",
        "platformName": "视频号",
        "nickname": "测试视频号",
        "loginStatus": "登录有效",
        "fansTotal": 540,
    },
]


def _sha256_file(path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    total = 0
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
    return total, h.hexdigest()


def seed_mock_vcat_home(vcat_home: Path, *, user_id: str = "900001", nickname: str = "Linux仿真推广器", port: int = 3199) -> None:
    """Create realistic local.config and SQLite vcat.db so vcat_agent detects promoter identity."""
    vcat_home.mkdir(parents=True, exist_ok=True)
    cfg = {
        "Login_default_id": user_id,
        "mcp-setting": {
            "enabled": True,
            "port": port,
            "userId": user_id,
            "writeModules": {"publish": True, "draft": True, "account": True},
        },
    }
    (vcat_home / "local.config").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    user_dir = vcat_home / user_id
    user_dir.mkdir(parents=True, exist_ok=True)
    db_path = user_dir / "vcat.db"
    con = sqlite3.connect(str(db_path))
    try:
        con.execute(
            "CREATE TABLE IF NOT EXISTS user (user_id TEXT, sub_id TEXT, name TEXT, nickname TEXT, phone TEXT, avatar TEXT, lastLogin TEXT)"
        )
        con.execute("DELETE FROM user")
        con.execute(
            "INSERT INTO user (user_id, sub_id, name, nickname, phone, avatar, lastLogin) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, "", nickname, nickname, "13800138000", "", datetime.now(timezone.utc).isoformat()),
        )
        con.commit()
    finally:
        con.close()


class MockVcatState:
    def __init__(self, *, accounts: list[dict[str, Any]], require_local_file: bool = True) -> None:
        self.lock = threading.Lock()
        self.accounts = list(accounts)
        self.require_local_file = require_local_file
        self.calls: list[dict[str, Any]] = []
        self.drafts: list[dict[str, Any]] = []
        self.publish_tasks: list[dict[str, Any]] = []
        self.login_links: list[dict[str, Any]] = []

    def _validate_media_path(self, raw_path: str | None) -> dict[str, Any]:
        if not raw_path:
            return {"present": False}
        text = str(raw_path).strip()
        if text.startswith("http://") or text.startswith("https://"):
            if self.require_local_file:
                raise ValueError(f"Mock MCP 拒绝接收远程 URL，期望本地文件路径: {text}")
            return {"present": True, "is_local_file": False, "path": text}
        p = Path(text)
        if not p.is_file():
            raise FileNotFoundError(f"本地媒体文件不存在: {text}")
        size, sha = _sha256_file(p)
        return {"present": True, "is_local_file": True, "path": str(p.resolve()), "bytes": size, "sha256": sha}

    def handle_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            audit_entry: dict[str, Any] = {"tool": name, "arguments": args, "ts": now_str}
            try:
                if name == "vcat_list_accounts":
                    page = max(1, int(args.get("page") or 1))
                    page_size = max(1, int(args.get("pageSize") or 100))
                    start = (page - 1) * page_size
                    data = {"total": len(self.accounts), "list": self.accounts[start : start + page_size]}
                elif name == "vcat_create_draft":
                    vinfo = self._validate_media_path(args.get("videoPath"))
                    cinfo = self._validate_media_path(args.get("cover"))
                    audit_entry["video_verified"] = vinfo
                    audit_entry["cover_verified"] = cinfo
                    did = f"mock-draft-{len(self.drafts) + 1}"
                    entry = {
                        "id": did,
                        "draftId": did,
                        "title": args.get("title", ""),
                        "platform": args.get("platform", ""),
                        "uid": args.get("uid", ""),
                        "videoPath": args.get("videoPath", ""),
                        "videoSha256": vinfo.get("sha256"),
                        "videoBytes": vinfo.get("bytes"),
                        "createTime": now_str,
                        "status": "saved",
                    }
                    self.drafts.append(entry)
                    data = {"success": True, "id": did, "draftId": did}
                elif name == "vcat_list_drafts":
                    data = {"total": len(self.drafts), "list": list(self.drafts)}
                elif name == "vcat_create_publish_task":
                    vinfo = self._validate_media_path(args.get("videoPath"))
                    cinfo = self._validate_media_path(args.get("cover"))
                    audit_entry["video_verified"] = vinfo
                    audit_entry["cover_verified"] = cinfo
                    tid = f"mock-task-{len(self.publish_tasks) + 1}"
                    pid = f"mock-post-{len(self.publish_tasks) + 1}"
                    entry = {
                        "id": tid,
                        "taskId": tid,
                        "postId": pid,
                        "title": args.get("title", ""),
                        "platform": args.get("platform", ""),
                        "uid": args.get("uid", ""),
                        "videoPath": args.get("videoPath", ""),
                        "videoSha256": vinfo.get("sha256"),
                        "videoBytes": vinfo.get("bytes"),
                        "status": "published",
                        "shareUrl": f"https://sim.platform.local/post/{pid}",
                        "createTime": now_str,
                    }
                    self.publish_tasks.append(entry)
                    data = {"success": True, "id": tid, "taskId": tid, "status": "published"}
                elif name == "vcat_publish_draft":
                    did = str(args.get("draftId") or args.get("id") or "")
                    tid = f"mock-task-from-draft-{len(self.publish_tasks) + 1}"
                    pid = f"mock-post-draft-{len(self.publish_tasks) + 1}"
                    entry = {
                        "id": tid,
                        "taskId": tid,
                        "draftId": did,
                        "postId": pid,
                        "status": "published",
                        "shareUrl": f"https://sim.platform.local/post/{pid}",
                        "createTime": now_str,
                    }
                    self.publish_tasks.append(entry)
                    data = {"success": True, "id": tid, "taskId": tid, "draftId": did, "status": "published"}
                elif name == "vcat_list_publish_tasks":
                    data = {"total": len(self.publish_tasks), "list": list(self.publish_tasks)}
                elif name == "vcat_cancel_publish_task":
                    data = {"success": True}
                elif name == "vcat_list_verify_results":
                    data = {"total": 0, "list": []}
                elif name == "vcat_create_login_link":
                    lid = 50000 + len(self.login_links) + 1
                    self.login_links.append({"id": lid, "url": f"https://sim.login.local/{lid}", "createTime": now_str})
                    data = {"success": True, "id": lid}
                elif name == "vcat_list_login_links":
                    data = {"total": len(self.login_links), "list": list(self.login_links)}
                else:
                    data = {"success": True, "tool": name}
                audit_entry["ok"] = True
                self.calls.append(audit_entry)
                return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]}
            except Exception as exc:
                audit_entry["ok"] = False
                audit_entry["error"] = str(exc)
                self.calls.append(audit_entry)
                return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}


class _ReuseHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def start_mock_vcat_server(
    *,
    bind: str = "127.0.0.1",
    port: int = 3199,
    token: str = "mock-mcp-token-secret",
    accounts: list[dict[str, Any]] | None = None,
    require_local_file: bool = True,
) -> tuple[ThreadingHTTPServer, MockVcatState]:
    state = MockVcatState(accounts=accounts if accounts is not None else DEFAULT_ACCOUNTS, require_local_file=require_local_file)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, obj: Any, extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/health":
                with state.lock:
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "accounts_count": len(state.accounts),
                            "calls_count": len(state.calls),
                            "drafts_count": len(state.drafts),
                            "publish_tasks_count": len(state.publish_tasks),
                        },
                    )
                return
            if self.path == "/audit":
                with state.lock:
                    self._send_json(
                        200,
                        {
                            "calls": list(state.calls),
                            "drafts": list(state.drafts),
                            "publish_tasks": list(state.publish_tasks),
                        },
                    )
                return
            self._send_json(404, {"detail": "not found"})

        def do_POST(self) -> None:
            if self.path != "/mcp":
                self._send_json(404, {"detail": "not found"})
                return
            if token and self.headers.get("Authorization") != f"Bearer {token}":
                self._send_json(401, {"error": "unauthorized"})
                return
            clen = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(clen).decode("utf-8")) if clen > 0 else {}
            method = body.get("method")
            req_id = body.get("id")
            if method == "notifications/initialized":
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if method == "initialize":
                res = {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"tools": {"listChanged": True}},
                    "serverInfo": {"name": "vcat-mock-linux", "version": "3.1.0"},
                }
            elif method == "tools/list":
                res = {
                    "tools": [
                        {"name": t, "description": t}
                        for t in (
                            "vcat_list_accounts",
                            "vcat_create_draft",
                            "vcat_list_drafts",
                            "vcat_create_publish_task",
                            "vcat_publish_draft",
                            "vcat_list_publish_tasks",
                            "vcat_cancel_publish_task",
                        )
                    ]
                }
            elif method == "tools/call":
                params = body.get("params") or {}
                res = state.handle_tool(str(params.get("name") or ""), params.get("arguments") or {})
            else:
                res = {"isError": True, "content": [{"type": "text", "text": f"unsupported method: {method}"}]}

            self._send_json(200, {"jsonrpc": "2.0", "id": req_id, "result": res}, {"Mcp-Session-Id": "mock-vcat-session"})

    srv = _ReuseHTTPServer((bind, port), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, state


def main() -> int:
    parser = argparse.ArgumentParser(description="Mock Xiaovmao MCP server for headless Linux testing")
    parser.add_argument("--bind", default=os.environ.get("MOCK_VCAT_BIND", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MOCK_VCAT_PORT", "3199")))
    parser.add_argument("--token", default=os.environ.get("MOCK_VCAT_TOKEN", "mock-mcp-token-secret"))
    parser.add_argument("--vcat-home", default=os.environ.get("VCAT_HOME", ""))
    parser.add_argument("--user-id", default=os.environ.get("MOCK_VCAT_USER_ID", "900001"))
    parser.add_argument("--nickname", default=os.environ.get("MOCK_VCAT_NICKNAME", "Linux仿真推广器"))
    parser.add_argument("--accounts-json", default=os.environ.get("MOCK_VCAT_ACCOUNTS_JSON", ""))
    args = parser.parse_args()

    accounts = DEFAULT_ACCOUNTS
    if args.accounts_json:
        accounts = json.loads(args.accounts_json)
    if args.vcat_home:
        seed_mock_vcat_home(Path(args.vcat_home).expanduser(), user_id=args.user_id, nickname=args.nickname, port=args.port)

    srv, _ = start_mock_vcat_server(bind=args.bind, port=args.port, token=args.token, accounts=accounts, require_local_file=True)
    actual_port = srv.server_address[1]
    print(f"mock_vcat_mcp listening on http://{args.bind}:{actual_port}/mcp (audit: /audit)", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        srv.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
