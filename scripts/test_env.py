#!/usr/bin/env python3
"""Isolated local test environment manager for acquisition-space publishing & local-agent verification.

Strictly isolated from production:
- Data dir: .data/test-publish-env (never touches .data/system.db)
- Web API/UI: http://127.0.0.1:8797 (ENABLE_IN_PROCESS_PUBLISH_WORKER=false)
- Standalone publish_service: http://127.0.0.1:8021/healthz
- Local companion Agent: state ~/.acquisition-vcat-agent-test, local helper port 18909
- Sets ACQ_SKIP_USER_ENV=1 so ~/.zshrc and launchctl are never modified.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zlib

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / ".data" / "test-publish-env"
LOGS_DIR = DATA_DIR / "logs"
SAMPLE_DIR = DATA_DIR / "sample_media"
PIDS_FILE = DATA_DIR / "pids.json"
SEED_FILE = DATA_DIR / "seed_state.json"
AGENT_STATE_DIR = Path.home() / ".acquisition-vcat-agent-test"

WEB_PORT = 8797
PUBLISH_PORT = 8021
AGENT_LOCAL_PORT = 18909
MCP_PORT = 3199
WEB_URL = f"http://127.0.0.1:{WEB_PORT}"
PUBLISH_HEALTH_URL = f"http://127.0.0.1:{PUBLISH_PORT}/healthz"
AGENT_HEALTH_URL = f"http://127.0.0.1:{AGENT_LOCAL_PORT}/health"
MCP_URL = f"http://127.0.0.1:{MCP_PORT}/mcp"


def _python_bin() -> str:
    venv_py = ROOT / "backend" / ".venv" / "bin" / "python"
    return str(venv_py) if venv_py.is_file() else sys.executable


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _http_get_json(url: str, timeout: float = 2.0) -> tuple[int, dict | None]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8"))
        except Exception:
            return exc.code, None
    except Exception:
        return 0, None


def _load_pids() -> dict[str, int]:
    if not PIDS_FILE.is_file():
        return {}
    try:
        return json.loads(PIDS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_pids(pids: dict[str, int]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PIDS_FILE.write_text(json.dumps(pids, indent=2) + "\n", encoding="utf-8")


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _stop_pid(pid: int | None, label: str) -> bool:
    if not _pid_alive(pid):
        return False
    try:
        os.killpg(os.getpgid(pid), signal.SIGTERM)
    except Exception:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return False
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            print(f"[stop] {label} (pid={pid}) stopped")
            return True
        time.sleep(0.2)
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except Exception:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    print(f"[stop] {label} (pid={pid}) force-killed")
    return True


def _resolve_mcp_token() -> str:
    env_tok = os.environ.get("VCAT_MCP_TOKEN", "").strip()
    if env_tok:
        return env_tok
    candidates = [
        Path.home() / ".acquisition-vcat-agent" / "vcat_agent.env",
        ROOT / "executor" / "vcat_agent.env",
        ROOT / ".env",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if s.startswith("VCAT_MCP_TOKEN=") and not s.startswith("#"):
                val = s.split("=", 1)[1].strip().strip('"').strip("'")
                if val:
                    return val
    return ""


def _wait_ready(url: str, label: str, proc: subprocess.Popen, timeout_sec: float = 25.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"{label} exited prematurely with code {proc.returncode}")
        code, _ = _http_get_json(url, timeout=1.5)
        if code == 200:
            return
        time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {label} at {url}")


def _make_png(path: Path, width: int, height: int, rgb: tuple[int, int, int], stripe_rgb: tuple[int, int, int]) -> Path:
    """Create a valid RGB PNG image with horizontal color bands using pure Python stdlib."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    row_a = b"\x00" + bytes(rgb) * width
    row_b = b"\x00" + bytes(stripe_rgb) * width
    raw = bytearray()
    band = max(20, height // 12)
    for y in range(height):
        raw.extend(row_a if (y // band) % 2 == 0 else row_b)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"".join([
        b"\x89PNG\r\n\x1a\n",
        chunk(b"IHDR", ihdr),
        chunk(b"IDAT", zlib.compress(bytes(raw), level=6)),
        chunk(b"IEND", b""),
    ])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    return path


def _make_mp4(path: Path, duration_sec: int = 4, *, target_mb: int = 0) -> Path:
    """Generate a valid H.264/AAC vertical 720x1280 MP4 using ffmpeg (or padded valid MP4 for large video tests)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required to generate playable test MP4 files")
    cmd = [
        ffmpeg,
        "-y",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size=720x1280:rate=30:duration={duration_sec}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:duration={duration_sec}",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-preset",
        "ultrafast",
        "-c:a",
        "aac",
        "-b:a",
        "96k",
        "-movflags",
        "+faststart",
        str(path),
    ]
    subprocess.run(cmd, check=True)
    if target_mb > 0:
        # Append a standard MP4 'free' (skip/padding) atom so the container stays 100% valid while reaching target_mb.
        current = path.stat().st_size
        desired = target_mb * 1024 * 1024
        if desired > current + 16:
            pad_total = desired - current
            with path.open("ab") as fh:
                chunk_size = 8 * 1024 * 1024
                rem = pad_total
                while rem > 0:
                    atom_sz = min(rem, chunk_size)
                    if atom_sz < 8:
                        break
                    fh.write(struct.pack(">I4s", atom_sz, b"free"))
                    fh.write(b"\x00" * (atom_sz - 8))
                    rem -= atom_sz
    return path


def cmd_start(_args: argparse.Namespace) -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    pids = _load_pids()
    py = _python_bin()

    # 1. Web server on 8797
    web_code, _ = _http_get_json(f"{WEB_URL}/api/health")
    if web_code == 200:
        print(f"[start] web already healthy on {WEB_URL}")
    else:
        if _port_open(WEB_PORT):
            raise RuntimeError(f"Port {WEB_PORT} is already in use by another process")
        env = {
            **os.environ,
            "ACQUISITION_DATA_DIR": str(DATA_DIR),
            "ACQUISITION_PORT": str(WEB_PORT),
            "ENABLE_IN_PROCESS_PUBLISH_WORKER": "false",
            "PYTHONUNBUFFERED": "1",
        }
        with (LOGS_DIR / "web.log").open("ab") as log:
            p_web = subprocess.Popen(
                [py, "-m", "uvicorn", "backend.app.main:create_app", "--factory", "--host", "127.0.0.1", "--port", str(WEB_PORT)],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
        pids["web"] = p_web.pid
        _save_pids(pids)
        _wait_ready(f"{WEB_URL}/api/health", "web", p_web)
        print(f"[start] web ready at {WEB_URL} (pid={p_web.pid})")

    # 2. Standalone publish_service on 8021
    pub_code, _ = _http_get_json(PUBLISH_HEALTH_URL)
    if pub_code == 200:
        print(f"[start] publish_service already healthy on {PUBLISH_HEALTH_URL}")
    else:
        if _port_open(PUBLISH_PORT):
            raise RuntimeError(f"Port {PUBLISH_PORT} is already in use by another process")
        env = {
            **os.environ,
            "ACQUISITION_DATA_DIR": str(DATA_DIR),
            "PUBLISH_SERVICE_HOST": "127.0.0.1",
            "PUBLISH_SERVICE_PORT": str(PUBLISH_PORT),
            "PYTHONUNBUFFERED": "1",
        }
        with (LOGS_DIR / "publish_service.log").open("ab") as log:
            p_pub = subprocess.Popen(
                [py, "-m", "backend.app.publish_service.main"],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
        pids["publish_service"] = p_pub.pid
        _save_pids(pids)
        _wait_ready(PUBLISH_HEALTH_URL, "publish_service", p_pub)
        print(f"[start] publish_service ready at {PUBLISH_HEALTH_URL} (pid={p_pub.pid})")

    return 0


def cmd_stop(_args: argparse.Namespace) -> int:
    pids = _load_pids()
    for name in ("agent", "publish_service", "web"):
        _stop_pid(pids.get(name), name)
        pids.pop(name, None)
    if DATA_DIR.exists():
        _save_pids(pids)
    return 0


def cmd_stop_agent(_args: argparse.Namespace) -> int:
    pids = _load_pids()
    _stop_pid(pids.get("agent"), "agent")
    pids.pop("agent", None)
    if DATA_DIR.exists():
        _save_pids(pids)
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    pids = _load_pids()
    web_code, web_body = _http_get_json(f"{WEB_URL}/api/health")
    pub_code, pub_body = _http_get_json(PUBLISH_HEALTH_URL)
    ag_code, ag_body = _http_get_json(AGENT_HEALTH_URL)
    info = {
        "data_dir": str(DATA_DIR),
        "agent_state_dir": str(AGENT_STATE_DIR),
        "web": {"url": WEB_URL, "pid": pids.get("web"), "alive": _pid_alive(pids.get("web")), "http": web_code, "body": web_body},
        "publish_service": {"url": PUBLISH_HEALTH_URL, "pid": pids.get("publish_service"), "alive": _pid_alive(pids.get("publish_service")), "http": pub_code, "body": pub_body},
        "agent": {"url": AGENT_HEALTH_URL, "pid": pids.get("agent"), "alive": _pid_alive(pids.get("agent")), "http": ag_code, "body": ag_body},
        "local_mcp_3199_open": _port_open(MCP_PORT),
        "mcp_token_configured": bool(_resolve_mcp_token()),
    }
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def cmd_reset(args: argparse.Namespace) -> int:
    cmd_stop(args)
    if DATA_DIR.exists():
        assert DATA_DIR.name == "test-publish-env"
        shutil.rmtree(DATA_DIR)
        print(f"[reset] removed {DATA_DIR}")
    if AGENT_STATE_DIR.exists():
        assert AGENT_STATE_DIR.name == ".acquisition-vcat-agent-test"
        shutil.rmtree(AGENT_STATE_DIR)
        print(f"[reset] removed {AGENT_STATE_DIR}")
    return 0


def _login_session() -> tuple[str, dict[str, str]]:
    req = urllib.request.Request(
        f"{WEB_URL}/api/auth/login",
        data=json.dumps({"username": "admin", "password": "admin"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        cookie = resp.headers.get("Set-Cookie", "")
        session_val = cookie.split(";", 1)[0]
        return session_val, {"Cookie": session_val, "Content-Type": "application/json"}


def _api_json(method: str, path_str: str, headers: dict[str, str], payload: dict | None = None) -> dict | list:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(f"{WEB_URL}{path_str}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def cmd_seed(args: argparse.Namespace) -> int:
    code, _ = _http_get_json(f"{WEB_URL}/api/health")
    if code != 200:
        raise RuntimeError(f"Test web server not running at {WEB_URL}. Run `start` first.")

    cookie, headers = _login_session()
    teams = _api_json("GET", "/api/teams", headers)
    team = next((t for t in teams if t["name"] == "阿莫联调测试组"), None)
    if not team:
        team = _api_json("POST", "/api/teams", headers, {"name": "阿莫联调测试组"})

    ips = _api_json("GET", "/api/ips", headers)
    ip = next((i for i in ips if i["name"] == "阿莫测试IP"), None)
    if not ip:
        ip = _api_json("POST", "/api/ips", headers, {"name": "阿莫测试IP", "team_id": team["id"], "bio": "隔离测试环境专用联调 IP"})

    # Ensure a verified knowledge document exists
    docs = _api_json("GET", "/api/knowledge", headers)
    doc = next((d for d in docs if d.get("status") == "verified"), None)
    if not doc:
        boundary = "----AcqTestSeedBoundary7MA4YWxkTrZu0gW"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="category_id"\r\n\r\n'
            f"product-medical-standard\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="files"; filename="amo_facts.md"\r\n'
            f"Content-Type: text/markdown\r\n\r\n"
            f"阿莫实机联调专用核验知识：仅用于本地 8797 隔离测试环境验收。\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{WEB_URL}/api/knowledge/preview",
            data=body,
            headers={"Cookie": cookie, "Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            batch = json.loads(resp.read().decode("utf-8"))
        confirmed = _api_json("POST", "/api/knowledge/confirm", headers, {"batch_id": batch["id"]})
        doc = confirmed["items"][0]
        doc = _api_json("PATCH", f"/api/knowledge/{doc['id']}", headers, {"status": "verified"})

    # Seed approved drafts for all test scenarios
    specs = [
        ("local_video_draft", "联调测试-本机零上传视频", "本条为本地隔离环境零上传视频联调草稿，仅用于技术联调验收。", "本机零上传视频联调说明"),
        ("pics_multi_draft", "联调测试-多图图文草稿", "本条为多图图文联调测试稿件，验证三张有序图片直传。", "多图图文联调测试说明"),
        ("pics_long_draft", "联调测试-长图直发草稿", "本条为长图直发联调测试稿件，验证不切图直传长图。", "长图直发联调测试说明"),
        ("server_video_draft", "联调测试-服务端托管回归", "本条为服务端托管视频下载回归联调草稿。", "服务端托管视频回归说明"),
        ("private_publish_draft", "联调测试-仅自己可见实发", "本条为仅自己可见技术验收稿件，测试完成后可清理。", "仅自己可见技术联调验收"),
        ("large_video_draft", "联调测试-大视频长耗时测试", "本条为大视频零上传与长耗时心跳续租联调稿件。", "大视频长耗时联调验收"),
    ]
    existing_drafts = _api_json("GET", "/api/drafts", headers)
    drafts_map: dict[str, dict] = {}
    for key, title, body_text, copy_text in specs:
        found = next((d for d in existing_drafts if d["title"] == title), None)
        if not found:
            found = _api_json(
                "POST",
                "/api/drafts",
                headers,
                {
                    "ip_id": ip["id"],
                    "title": title,
                    "body": body_text,
                    "publish_copy": copy_text,
                    "fact_status": "none",
                    "sources": [{"id": doc["id"], "hash": doc["hash"], "title": doc["title"]}],
                },
            )
        if found.get("approved_version") != found.get("version"):
            found = _api_json("POST", f"/api/drafts/{found['id']}/approve", headers, {"version": found["version"]})
        drafts_map[key] = {"id": found["id"], "title": found["title"], "version": found["version"]}

    # Generate valid sample media files in .data/test-publish-env/sample_media/
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
    small_mp4 = _make_mp4(SAMPLE_DIR / "small_demo.mp4", duration_sec=4)
    cover_png = _make_png(SAMPLE_DIR / "cover_demo.png", 720, 960, (42, 92, 168), (64, 128, 212))
    cover2_png = _make_png(SAMPLE_DIR / "cover2_demo.png", 960, 720, (168, 72, 42), (212, 110, 64))
    pic1_png = _make_png(SAMPLE_DIR / "pic_1.png", 1080, 1440, (36, 132, 118), (68, 172, 154))
    pic2_png = _make_png(SAMPLE_DIR / "pic_2.png", 1080, 1440, (120, 76, 168), (156, 108, 206))
    pic3_png = _make_png(SAMPLE_DIR / "pic_3.png", 1080, 1440, (186, 124, 38), (224, 160, 68))
    long_png = _make_png(SAMPLE_DIR / "long_image.png", 1080, 3600, (44, 62, 80), (72, 102, 132))
    media_map = {
        "small_mp4": str(small_mp4.resolve()),
        "cover_png": str(cover_png.resolve()),
        "cover2_png": str(cover2_png.resolve()),
        "pics": [str(pic1_png.resolve()), str(pic2_png.resolve()), str(pic3_png.resolve())],
        "long_png": str(long_png.resolve()),
    }
    if getattr(args, "with_large_video", False):
        large_mp4 = _make_mp4(SAMPLE_DIR / "large_demo_120mb.mp4", duration_sec=5, target_mb=120)
        media_map["large_mp4"] = str(large_mp4.resolve())

    seed_state = {
        "web_url": WEB_URL,
        "team_id": team["id"],
        "ip_id": ip["id"],
        "knowledge_id": doc["id"],
        "drafts": drafts_map,
        "media": media_map,
    }
    SEED_FILE.write_text(json.dumps(seed_state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(seed_state, ensure_ascii=False, indent=2))
    return 0


def cmd_start_agent(args: argparse.Namespace) -> int:
    code, _ = _http_get_json(f"{WEB_URL}/api/health")
    if code != 200:
        raise RuntimeError(f"Test web server not running at {WEB_URL}. Run `start` first.")
    if not _port_open(MCP_PORT):
        raise RuntimeError(f"Local desktop MCP server not listening on 127.0.0.1:{MCP_PORT}")
    token = _resolve_mcp_token()
    if not token:
        raise RuntimeError("VCAT_MCP_TOKEN not found in env or ~/.acquisition-vcat-agent/vcat_agent.env")

    pids = _load_pids()
    if _pid_alive(pids.get("agent")) and _http_get_json(AGENT_HEALTH_URL)[0] == 200:
        print(f"[start-agent] test agent already healthy on {AGENT_HEALTH_URL} (pid={pids.get('agent')})")
        return 0
    if _port_open(AGENT_LOCAL_PORT):
        raise RuntimeError(f"Port {AGENT_LOCAL_PORT} is already in use")

    AGENT_STATE_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    py = _python_bin()
    env = {
        **os.environ,
        "ACQ_SKIP_USER_ENV": "1",
        "VCAT_MCP_TOKEN": token,
        "PYTHONUNBUFFERED": "1",
    }

    if getattr(args, "reuse", False) and (AGENT_STATE_DIR / "node_credentials.json").is_file():
        cmd = [
            py,
            str(ROOT / "executor" / "vcat_agent.py"),
            "--server",
            WEB_URL,
            "--mcp-url",
            MCP_URL,
            "--local-port",
            str(AGENT_LOCAL_PORT),
            "--state-dir",
            str(AGENT_STATE_DIR),
            "--poll-wait",
            "5",
        ]
    else:
        _, headers = _login_session()
        pair = _api_json("POST", "/api/ops/nodes/pair-code", headers, {"label": args.label})
        cmd = [
            py,
            str(ROOT / "executor" / "vcat_agent.py"),
            "--server",
            WEB_URL,
            "--pair-token",
            pair["pair_code"],
            "--mcp-url",
            MCP_URL,
            "--node-name",
            args.label,
            "--local-port",
            str(AGENT_LOCAL_PORT),
            "--state-dir",
            str(AGENT_STATE_DIR),
            "--poll-wait",
            "5",
        ]
    with (LOGS_DIR / "agent.log").open("ab") as log:
        proc = subprocess.Popen(
            cmd,
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    pids["agent"] = proc.pid
    _save_pids(pids)
    _wait_ready(AGENT_HEALTH_URL, "test_agent", proc, timeout_sec=20.0)
    print(f"[start-agent] test agent ready at {AGENT_HEALTH_URL} (pid={proc.pid}, state={AGENT_STATE_DIR})")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Isolated test environment manager for acquisition-space")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("start", help="Start isolated web (8797) and publish_service (8021)")
    sub.add_parser("stop", help="Stop isolated web, publish_service, and test agent")
    sub.add_parser("status", help="Show isolated test environment status")
    sub.add_parser("reset", help="Stop and wipe .data/test-publish-env and ~/.acquisition-vcat-agent-test")
    p_seed = sub.add_parser("seed", help="Seed test team, IP, verified knowledge, approved drafts & sample media")
    p_seed.add_argument("--with-large-video", action="store_true", help="Also generate a 120MB valid MP4 test file")
    p_ag = sub.add_parser("start-agent", help="Pair and start isolated test companion agent on port 18909")
    p_ag.add_argument("--label", default="阿莫联调测试本机")
    p_ag.add_argument("--reuse", action="store_true", help="Reuse existing saved credentials in ~/.acquisition-vcat-agent-test")
    sub.add_parser("stop-agent", help="Stop only the isolated test companion agent (for offline wakeup test)")

    args = parser.parse_args()
    handlers = {
        "start": cmd_start,
        "stop": cmd_stop,
        "status": cmd_status,
        "reset": cmd_reset,
        "seed": cmd_seed,
        "start-agent": cmd_start_agent,
        "stop-agent": cmd_stop_agent,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
