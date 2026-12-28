"""Regression tests for multi-platform plugin packs, COS_* env detection, COS 302 distribution,
optional-only pack-asr-local guardrails, role-aware error messages, and ffmpeg-only media.probe fallback.
"""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import stat
import sys
import tarfile
import zipfile

from fastapi.testclient import TestClient

from backend.app.db import ExecutorNode, User, now, uid
from backend.app.local_workshop import ai_escort, demo_storage, packs
from backend.app.main import create_app


def _make_fake_wheel(dest: Path, *, binary_rel: str, binary_bytes: bytes) -> str:
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("imageio_ffmpeg/__init__.py", "# fake\n")
        zf.writestr(binary_rel, binary_bytes)
    return hashlib.sha256(dest.read_bytes()).hexdigest()


class _FakeCosClient:
    """In-memory COS stub mirroring S3CompatibleOssDemoStorage public methods."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}

    def describe(self) -> dict:
        return {
            "storage_mode": "oss",
            "provider": "tencent_cos",
            "cos_enabled": True,
            "bucket": "fake-bucket-1234",
            "region": "ap-beijing",
            "host": "fake-bucket-1234.cos.ap-beijing.myqcloud.com",
            "browser_direct_upload": True,
            "read_mode": "cos_presigned_direct",
            "upload_mode": "cos_direct",
        }

    def presign_get_url(self, object_key: str, *, expires_in: int = 3600, attachment_filename: str | None = None) -> str:
        clean = object_key.lstrip("/")
        return f"https://fake-bucket-1234.cos.ap-beijing.myqcloud.com/{clean}?q-sign-algorithm=sha1&exp={expires_in}"

    def put_object(self, object_key: str, data: bytes, *, content_type: str = "application/octet-stream", timeout: int = 120) -> dict:
        clean = object_key.lstrip("/")
        self.objects[clean] = bytes(data)
        self.content_types[clean] = content_type
        return {"storage_mode": "oss", "object_key": clean, "size_bytes": len(data), "etag": hashlib.md5(data).hexdigest()}

    def put_file(self, object_key: str, file_path: Path, *, content_type: str = "application/octet-stream", timeout: int = 240) -> dict:
        return self.put_object(object_key, Path(file_path).read_bytes(), content_type=content_type, timeout=timeout)

    def head_object(self, object_key: str, *, timeout: int = 12) -> dict | None:
        clean = object_key.lstrip("/")
        raw = self.objects.get(clean)
        if raw is None:
            return None
        return {"exists": True, "object_key": clean, "size_bytes": len(raw), "etag": hashlib.md5(raw).hexdigest(), "content_type": self.content_types.get(clean, "")}

    def get_object_bytes(self, object_key: str, *, timeout: int = 60, max_bytes: int | None = None) -> bytes | None:
        clean = object_key.lstrip("/")
        raw = self.objects.get(clean)
        if raw is None:
            return None
        if max_bytes is not None and len(raw) > max_bytes:
            return None
        return raw

    def download_to_file(self, object_key: str, dest_path: Path, *, timeout: int = 180) -> bool:
        raw = self.get_object_bytes(object_key)
        if raw is None:
            return False
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(raw)
        return True


def _register_node(app, *, node_id: str, owner_id: str, platform_key: str, installed_packs: dict | None = None, secret: str = "node-secret-test") -> None:
    with app.state.Session() as db:
        ts = now()
        node = ExecutorNode(
            id=node_id,
            name=f"Node-{platform_key}",
            node_scope="client_local",
            owner_user_id=owner_id,
            transport_mode="agent_relay",
            status="online",
            last_heartbeat_at=ts,
            secret_hash=hashlib.sha256(secret.encode("utf-8")).hexdigest(),
            capabilities_json={
                "supports_local_workshop": True,
                "skill_runner_protocol": "v1",
                "platform_key": platform_key,
                "agent_version": "3.7.1",
                "local_port": 18900,
                "installed_packs": installed_packs or {},
            },
            created_at=ts,
            updated_at=ts,
        )
        db.add(node)
        db.commit()


def test_cos_env_recognizes_prod_cos_prefix_vars(monkeypatch, tmp_path: Path):
    for key in (
        "WORKSHOP_DEMO_STORAGE",
        "WORKSHOP_OSS_BUCKET",
        "WORKSHOP_OSS_REGION",
        "WORKSHOP_OSS_ENDPOINT",
        "WORKSHOP_OSS_ACCESS_KEY",
        "WORKSHOP_OSS_SECRET_KEY",
        "ACQ_COS_BUCKET",
        "ACQ_COS_REGION",
        "ACQ_COS_ENDPOINT",
        "ACQ_COS_SECRET_ID",
        "ACQ_COS_SECRET_KEY",
        "COS_BUCKET",
        "COS_REGION",
        "COS_ENDPOINT",
        "COS_SECRET_ID",
        "COS_SECRET_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setenv("COS_BUCKET", "huokekongjian-lite-1303033034")
    monkeypatch.setenv("COS_REGION", "ap-beijing")
    monkeypatch.setenv("COS_SECRET_ID", "AKID_TEST_123456")
    monkeypatch.setenv("COS_SECRET_KEY", "SK_TEST_ABCDEF")

    cos = demo_storage.get_workshop_cos_client(tmp_path)
    assert cos is not None
    desc = cos.describe()
    assert desc["cos_enabled"] is True
    assert desc["bucket"] == "huokekongjian-lite-1303033034"
    assert desc["region"] == "ap-beijing"

    # Explicit local_server opt-out must still disable COS
    monkeypatch.setenv("WORKSHOP_DEMO_STORAGE", "local_server")
    assert demo_storage.get_workshop_cos_client(tmp_path) is None


def test_cross_platform_media_core_wheel_build_and_sha_verification(monkeypatch, tmp_path: Path):
    wheel_dir = tmp_path / "wheels"
    wheel_dir.mkdir()
    arm_whl = wheel_dir / "imageio_ffmpeg-0.8.2-py3-none-macosx_12_0_arm64.whl"
    x64_whl = wheel_dir / "imageio_ffmpeg-0.8.2-py3-none-macosx_10_13_x86_64.whl"
    win_whl = wheel_dir / "imageio_ffmpeg-0.8.2-py3-none-win_amd64.whl"

    arm_sha = _make_fake_wheel(arm_whl, binary_rel="imageio_ffmpeg/binaries/ffmpeg-macos-aarch64-v9.0", binary_bytes=b"FAKE-ARM64-FFMPEG")
    x64_sha = _make_fake_wheel(x64_whl, binary_rel="imageio_ffmpeg/binaries/ffmpeg-macos-x86_64-v9.0", binary_bytes=b"FAKE-X64-FFMPEG")
    win_sha = _make_fake_wheel(win_whl, binary_rel="imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v9.0.exe", binary_bytes=b"MZ-FAKE-WIN64-FFMPEG")

    wheel_map = {
        "macos_arm64": {"url": "https://example.test/arm64.whl", "sha256": arm_sha},
        "macos_x64": {"url": "https://example.test/x64.whl", "sha256": x64_sha},
        "windows_x64": {"url": "https://example.test/win64.whl", "sha256": win_sha},
    }
    url_to_file = {
        "https://example.test/arm64.whl": arm_whl,
        "https://example.test/x64.whl": x64_whl,
        "https://example.test/win64.whl": win_whl,
    }
    monkeypatch.setattr(packs, "current_host_platform_key", lambda: "linux_x64")
    monkeypatch.setattr(packs, "_parse_uv_lock_imageio_ffmpeg_wheels", lambda: wheel_map)

    def _fetch(url: str, dest: Path) -> None:
        dest.write_bytes(url_to_file[url].read_bytes())

    data_dir = tmp_path / "data"
    res = packs.bootstrap_host_packs(
        data_dir,
        force=True,
        target_platforms=["macos_arm64", "macos_x64", "windows_x64"],
        allow_remote_fetch=True,
        wheel_fetcher=_fetch,
    )
    assert res["ok"] is True
    media_arts = res["catalog"]["packs"]["pack-media-core"]["artifacts"]
    assert set(media_arts.keys()) >= {"macos_arm64", "macos_x64", "windows_x64"}

    # Verify extracted archive structure and executable permissions
    for plat, expected_bin, expected_bytes in (
        ("macos_arm64", "bin/ffmpeg", b"FAKE-ARM64-FFMPEG"),
        ("windows_x64", "bin/ffmpeg.exe", b"MZ-FAKE-WIN64-FFMPEG"),
    ):
        archive = packs.packs_root(data_dir) / media_arts[plat]["relative_path"]
        with tarfile.open(archive, "r:gz") as tar:
            manifest = json.loads(tar.extractfile("manifest.json").read().decode("utf-8"))
            assert manifest["platform"] == plat
            assert manifest["entries"]["ffmpeg"] == expected_bin
            member = tar.getmember(expected_bin)
            assert member.mode & stat.S_IXUSR
            assert tar.extractfile(member).read() == expected_bytes

    # Tampered SHA-256 must be rejected
    bad_data_dir = tmp_path / "data_bad"
    bad_map = {"macos_arm64": {"url": "https://example.test/arm64.whl", "sha256": "0" * 64}}
    monkeypatch.setattr(packs, "_parse_uv_lock_imageio_ffmpeg_wheels", lambda: bad_map)
    bad_res = packs.bootstrap_host_packs(
        bad_data_dir,
        force=True,
        target_platforms=["macos_arm64"],
        allow_remote_fetch=True,
        wheel_fetcher=_fetch,
    )
    assert "macos_arm64" not in bad_res["catalog"]["packs"]["pack-media-core"]["artifacts"]
    assert any("SHA-256" in w for w in bad_res["warnings"])


def test_linux_host_auto_ensures_macos_arm64_pack_on_dispatch(monkeypatch, tmp_path: Path):
    wheel_file = tmp_path / "arm64.whl"
    arm_sha = _make_fake_wheel(wheel_file, binary_rel="imageio_ffmpeg/binaries/ffmpeg-macos-aarch64-v9.0", binary_bytes=b"ARM64-FFMPEG")
    monkeypatch.setattr(packs, "current_host_platform_key", lambda: "linux_x64")
    monkeypatch.setattr(
        packs,
        "_parse_uv_lock_imageio_ffmpeg_wheels",
        lambda: {"macos_arm64": {"url": "https://example.test/arm64.whl", "sha256": arm_sha}},
    )
    monkeypatch.setattr(packs, "_download_wheel_to_path", lambda url, dest, timeout=180: dest.write_bytes(wheel_file.read_bytes()))
    monkeypatch.setenv("WORKSHOP_PACK_ALLOW_REMOTE_FETCH", "1")
    monkeypatch.setenv("WORKSHOP_DEMO_STORAGE", "local_server")

    app = create_app(tmp_path / "data")
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).status_code == 200
        me = client.get("/api/auth/me").json()
        _register_node(app, node_id="node-m3", owner_id=me["id"], platform_key="macos_arm64")

        # Notice: NO manual /packs/bootstrap call beforehand!
        resp = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-media-video-local",
                "node_id": "node-m3",
                "title": "M3 自动补齐测试",
                "source_text": "第一条要点\n第二条要点\n第三条要点",
                "render_tier": "demo",
                "auto_install_packs": True,
            },
        )
        assert resp.status_code == 200, resp.text
        job = resp.json()
        planned = {p["pack_id"]: p for p in job["planned_packs"]}
        assert "pack-media-core" in planned
        assert planned["pack-media-core"]["platform_key"] == "macos_arm64"


def test_pure_cos_pack_hydration_302_download_and_legacy_installer_cos_redirect(monkeypatch, tmp_path: Path):
    fake_cos = _FakeCosClient()
    monkeypatch.setattr(packs, "get_workshop_cos_client", lambda data_dir=None, **kw: fake_cos)
    monkeypatch.setattr(demo_storage, "get_workshop_cos_client", lambda data_dir=None, **kw: fake_cos)
    monkeypatch.setattr("backend.app.operations.agent_routes.get_workshop_cos_client", lambda data_dir=None, **kw: fake_cos)

    # 1. Seed a legacy COS pack archive WITHOUT any local catalog.json
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        raw_m = json.dumps({"pack_id": "pack-media-core", "version": "1.0.0", "platform": "macos_arm64", "entries": {"ffmpeg": "bin/ffmpeg"}}).encode("utf-8")
        ti = tarfile.TarInfo("manifest.json")
        ti.size = len(raw_m)
        tar.addfile(ti, io.BytesIO(raw_m))
    archive_bytes = buf.getvalue()
    archive_sha = hashlib.sha256(archive_bytes).hexdigest()
    obj_key = "workshop-plugin-packs/pack-media-core/1.0.0/macos_arm64/pack-media-core-1.0.0-macos_arm64.tar.gz"
    fake_cos.put_object(obj_key, archive_bytes, content_type="application/gzip")

    app = create_app(tmp_path / "data")
    # Hydrate from COS via ensure_pack_artifact
    art = packs.ensure_pack_artifact(app.state.data_dir, "pack-media-core", "macos_arm64", allow_remote_fetch=False)
    assert art is not None
    assert art["sha256"] == archive_sha
    assert art["cos_object_key"] == obj_key

    # Delete local .tar.gz file to verify PURE COS 302 redirect works with zero local disk archive!
    local_tar = packs.packs_root(app.state.data_dir) / art["relative_path"]
    local_tar.unlink(missing_ok=True)
    assert not local_tar.exists()

    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).status_code == 200
        me = client.get("/api/auth/me").json()
        _register_node(app, node_id="node-cos-m3", owner_id=me["id"], platform_key="macos_arm64", secret="cos-secret-1")

        r_dl = client.get(
            "/internal/agents/plugin-packs/pack-media-core/1.0.0/macos_arm64",
            headers={"Authorization": "Bearer cos-secret-1"},
            follow_redirects=False,
        )
        assert r_dl.status_code == 302
        assert r_dl.headers["x-storage-mode"] == "oss"
        assert "fake-bucket-1234.cos.ap-beijing.myqcloud.com" in r_dl.headers["location"]

        # 2. Verify legacy /api/ops/agent/installer redirects 302 to COS and auto-syncs fresh local installer
        inst_dir = app.state.data_dir / "agent-installers"
        inst_dir.mkdir(parents=True, exist_ok=True)
        pkg = inst_dir / "AcquisitionAgent-macOS-arm64.pkg"
        pkg.write_bytes(b"NEW-PKG-CONTENT-V371")

        r_inst = client.get("/api/ops/agent/installer?os=macos_arm64", follow_redirects=False)
        assert r_inst.status_code == 302
        assert r_inst.headers.get("x-storage-mode") == "oss"
        assert "workshop-agent-installers/AcquisitionAgent-macOS-arm64.pkg" in r_inst.headers["location"]
        assert fake_cos.objects["workshop-agent-installers/AcquisitionAgent-macOS-arm64.pkg"] == b"NEW-PKG-CONTENT-V371"


def test_other_packs_spec_asr_guard_and_role_aware_error_messages(monkeypatch, tmp_path: Path):
    # Spec checks
    assert packs.STANDARD_PACK_SPECS["pack-web-render"]["arch_scoped"] is False
    assert packs.STANDARD_PACK_SPECS["pack-fonts-cjk"]["arch_scoped"] is False
    assert packs.STANDARD_PACK_SPECS["pack-asr-local"]["optional_only"] is True
    assert packs.STANDARD_PACK_SPECS["pack-asr-local"]["buildable"] is False

    # ai_escort must never put pack-asr-local into blocking required_packs
    sanitized = ai_escort.sanitize_escort_patch({"required_packs": ["pack-media-core", "pack-asr-local", "evil"]})
    assert sanitized["required_packs"] == ["pack-media-core"]
    repair = ai_escort._deterministic_repair_proposal(
        category="missing_pack",
        error_text="missing whisper asr pack-asr-local",
        skill_payload={"execution_mode": "client_hybrid", "compiler_kind": "local_media_transcribe", "required_packs": []},
        verify_inputs={},
        job_payload=None,
    )
    assert "pack-asr-local" not in (repair["patch"].get("required_packs") or [])
    assert "pack-media-core" in (repair["patch"].get("required_packs") or [])

    # Role-aware 409 error when offline and pack cannot be auto-built
    monkeypatch.setenv("WORKSHOP_PACK_ALLOW_REMOTE_FETCH", "0")
    monkeypatch.setenv("WORKSHOP_DEMO_STORAGE", "local_server")
    monkeypatch.setattr(packs, "current_host_platform_key", lambda: "linux_x64")

    app = create_app(tmp_path / "data")
    with app.state.Session() as db:
        from backend.app.security import password_hash

        member = User(
            id=uid(),
            username="zhangwei_test",
            name="张伟",
            role="member",
            password_hash=password_hash("MemberPass2026!"),
        )
        db.add(member)
        db.commit()
        member_id = member.id

    with TestClient(app) as admin_c, TestClient(app) as mem_c:
        assert admin_c.post("/api/auth/login", json={"username": "admin", "password": "admin"}).status_code == 200
        assert mem_c.post("/api/auth/login", json={"username": "zhangwei_test", "password": "MemberPass2026!"}).status_code == 200
        _register_node(app, node_id="node-zw-m3", owner_id=member_id, platform_key="macos_arm64")

        r_mem = mem_c.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-media-video-local",
                "node_id": "node-zw-m3",
                "title": "普通成员离线测试",
                "source_text": "一段保险科普",
            },
        )
        assert r_mem.status_code == 409
        assert "请联系管理员" in r_mem.json()["detail"]
        assert "顶部" not in r_mem.json()["detail"]

        r_adm = admin_c.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "workshop-media-video-local",
                "node_id": "node-zw-m3",
                "title": "管理员离线测试",
                "source_text": "一段保险科普",
            },
        )
        assert r_adm.status_code == 409
        assert "Skill 准入中心" in r_adm.json()["detail"]


def test_media_probe_falls_back_to_ffmpeg_stderr_when_ffprobe_missing(tmp_path: Path):
    repo_root = Path(__file__).resolve().parents[2]
    if str(repo_root / "executor") not in sys.path:
        sys.path.insert(0, str(repo_root / "executor"))
    import skill_runtime  # type: ignore

    state_dir = tmp_path / "agent_state"
    pm = skill_runtime.PluginManager(state_dir)
    assets = skill_runtime.LocalAssetRegistry(state_dir)
    runner = skill_runtime.SkillRunner(state_dir, pm, assets)

    pack_dir = pm.plugins_dir / "pack-media-core" / "1.0.0"
    bin_dir = pack_dir / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    fake_ffmpeg = bin_dir / "ffmpeg"
    fake_ffmpeg.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' "
        "\"Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'demo.mp4':\" "
        "\"  Duration: 00:00:12.50, start: 0.000000, bitrate: 1200 kb/s\" "
        "\"  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(progressive), 1080x1920, 1100 kb/s, 24 fps\" >&2\n"
        "exit 1\n",
        encoding="utf-8",
    )
    fake_ffmpeg.chmod(0o755)
    (pack_dir / "manifest.json").write_text(
        json.dumps({"pack_id": "pack-media-core", "version": "1.0.0", "entries": {"ffmpeg": "bin/ffmpeg"}}),
        encoding="utf-8",
    )
    pm._save_ledger({
        "schema_version": 1,
        "packs": {
            "pack-media-core": {
                "1.0.0": {
                    "version": "1.0.0",
                    "dir": str(pack_dir),
                    "sha256": "abc",
                    "size_bytes": 123,
                    "entries": {"ffmpeg": "bin/ffmpeg"},
                }
            }
        },
    })

    sample_mp4 = tmp_path / "demo.mp4"
    sample_mp4.write_bytes(b"0" * 2048)
    out = runner._op_media_probe({"input_file": str(sample_mp4)})
    assert out["ok"] is True
    assert out["width"] == 1080
    assert out["height"] == 1920
    assert out["codec"] == "h264"
    assert out["duration_sec"] == 12.5


def _make_fake_browser_shell_zip(dest: Path, *, cft_plat: str, bin_name: str, include_symlink: bool = True) -> None:
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zi_bin = zipfile.ZipInfo(f"chrome-headless-shell-{cft_plat}/{bin_name}")
        zi_bin.external_attr = (0o100755 << 16)
        zf.writestr(zi_bin, b"FAKE-HEADLESS-SHELL-BINARY")
        zf.writestr(f"chrome-headless-shell-{cft_plat}/icudtl.dat", b"FAKE-ICU")
        if include_symlink:
            zi_sym = zipfile.ZipInfo(f"chrome-headless-shell-{cft_plat}/bad_symlink")
            zi_sym.external_attr = (0o120777 << 16)
            zf.writestr(zi_sym, b"/etc/passwd")


def test_portable_browser_shell_repack_and_conditional_bare_machine_dispatch(monkeypatch, tmp_path: Path):
    arm_zip = tmp_path / "chrome-headless-shell-mac-arm64.zip"
    win_zip = tmp_path / "chrome-headless-shell-win64.zip"
    _make_fake_browser_shell_zip(arm_zip, cft_plat="mac-arm64", bin_name="chrome-headless-shell", include_symlink=True)
    _make_fake_browser_shell_zip(win_zip, cft_plat="win64", bin_name="chrome-headless-shell.exe", include_symlink=False)

    def _fake_fetch(url: str, dest: Path) -> None:
        if "mac-arm64" in url:
            dest.write_bytes(arm_zip.read_bytes())
        elif "win64" in url:
            dest.write_bytes(win_zip.read_bytes())
        else:
            raise RuntimeError(f"unexpected url {url}")

    # 1. Verify repacking strips symlinks, preserves executable bit, and creates valid PluginManager tar.gz
    data_dir = tmp_path / "repack_data"
    monkeypatch.setattr(packs, "current_host_platform_key", lambda: "linux_x64")
    monkeypatch.setenv("WORKSHOP_DEMO_STORAGE", "local_server")
    res = packs.bootstrap_host_packs(
        data_dir,
        force=True,
        target_platforms=["macos_arm64", "windows_x64"],
        include_browser_shell=True,
        allow_remote_fetch=True,
        wheel_fetcher=_fake_fetch,
    )
    bs_arts = res["catalog"]["packs"]["pack-browser-shell"]["artifacts"]
    assert set(bs_arts.keys()) >= {"macos_arm64", "windows_x64"}

    arm_tar = packs.packs_root(data_dir) / bs_arts["macos_arm64"]["relative_path"]
    with tarfile.open(arm_tar, "r:gz") as tar:
        names = tar.getnames()
        assert "manifest.json" in names
        assert "shell/chrome-headless-shell" in names
        assert not any("bad_symlink" in n for n in names)
        assert all(not m.issym() and not m.islnk() for m in tar.getmembers())
        assert tar.getmember("shell/chrome-headless-shell").mode & stat.S_IXUSR
        manifest = json.loads(tar.extractfile("manifest.json").read().decode("utf-8"))
        assert manifest["entries"]["browser_bin"] == "shell/chrome-headless-shell"

    # 2. Conditional dispatch: bare Mac (no Chrome/Edge) gets pack-browser-shell; Chrome-equipped Mac does NOT!
    monkeypatch.setattr(packs, "_download_wheel_to_path", lambda url, dest, timeout=300: _fake_fetch(url, dest))
    monkeypatch.setenv("WORKSHOP_PACK_ALLOW_REMOTE_FETCH", "1")
    app = create_app(tmp_path / "app_data")
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "admin"}).status_code == 200
        me = client.get("/api/auth/me").json()

        # Import legacy Guizang HTML card skill (requires pack-web-render)
        imp = client.post("/api/admin/local-workshop/studio/import/legacy", json={"import_all": True})
        assert imp.status_code == 200
        # Register 2 nodes: bare Mac (no system_browsers) and Chrome Mac (eligible Chrome 159)
        _register_node(app, node_id="node-bare-mac", owner_id=me["id"], platform_key="macos_arm64")
        with app.state.Session() as db:
            ts = now()
            chrome_node = ExecutorNode(
                id="node-chrome-mac",
                name="Node-Chrome-Mac",
                node_scope="client_local",
                owner_user_id=me["id"],
                transport_mode="agent_relay",
                status="online",
                last_heartbeat_at=ts,
                secret_hash=hashlib.sha256(b"chrome-secret").hexdigest(),
                capabilities_json={
                    "supports_local_workshop": True,
                    "skill_runner_protocol": "v1",
                    "platform_key": "macos_arm64",
                    "agent_version": "3.7.1",
                    "local_port": 18900,
                    "system_browsers": [{"kind": "chrome", "path": "/Applications/Google Chrome.app", "major": 159, "eligible": True}],
                    "installed_packs": {},
                },
                created_at=ts,
                updated_at=ts,
            )
            db.add(chrome_node)
            db.commit()

        # Dispatch HTML card to bare Mac -> pack-browser-shell MUST be auto-ensured & attached
        r_bare = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "copy-guizang-social-card",
                "node_id": "node-bare-mac",
                "title": "裸机 HTML 卡片测试",
                "source_text": "家庭医疗险配置三原则\n1. 先保大病\n2. 再看续保",
                "auto_install_packs": True,
            },
        )
        assert r_bare.status_code == 200, r_bare.text
        bare_packs = {p["pack_id"]: p for p in r_bare.json()["planned_packs"]}
        assert "pack-web-render" in bare_packs
        assert "pack-browser-shell" in bare_packs
        assert bare_packs["pack-browser-shell"]["platform_key"] == "macos_arm64"
        assert bare_packs["pack-browser-shell"]["required"] is False

        # Dispatch HTML card to Chrome-equipped Mac -> pack-browser-shell MUST NOT be attached (0 MB download!)
        r_chrome = client.post(
            "/api/admin/local-workshop/jobs",
            json={
                "skill_id": "copy-guizang-social-card",
                "node_id": "node-chrome-mac",
                "title": "有 Chrome 机器 HTML 卡片测试",
                "source_text": "家庭医疗险配置三原则\n1. 先保大病\n2. 再看续保",
                "auto_install_packs": True,
            },
        )
        assert r_chrome.status_code == 200, r_chrome.text
        chrome_packs = {p["pack_id"] for p in r_chrome.json()["planned_packs"]}
        assert "pack-web-render" in chrome_packs
        assert "pack-browser-shell" not in chrome_packs


def test_skill_runner_uses_portable_headless_shell_when_no_host_browser(monkeypatch, tmp_path: Path):
    repo_root = Path(__file__).resolve().parents[2]
    if str(repo_root / "executor") not in sys.path:
        sys.path.insert(0, str(repo_root / "executor"))
    import skill_runtime  # type: ignore
    from PIL import Image
    import threading

    monkeypatch.setattr(skill_runtime, "_probe_system_browsers", lambda: [])

    state_dir = tmp_path / "agent_state"
    pm = skill_runtime.PluginManager(state_dir)
    assets = skill_runtime.LocalAssetRegistry(state_dir)
    runner = skill_runtime.SkillRunner(state_dir, pm, assets)

    pack_dir = pm.plugins_dir / "pack-browser-shell" / "1.0.0"
    shell_dir = pack_dir / "shell"
    shell_dir.mkdir(parents=True, exist_ok=True)
    fake_shell = shell_dir / "chrome-headless-shell"

    # Script verifies `--headless` (NOT `--headless=new`) and writes a valid PNG to `--screenshot=<path>`
    fake_png = tmp_path / "seed.png"
    Image.new("RGB", (640, 480), (20, 80, 160)).save(fake_png, format="PNG")
    # Pad PNG > 512 bytes with a simple gradient image
    im = Image.new("RGB", (640, 480))
    im.putdata([((x * 3) % 256, (y * 5) % 256, 128) for y in range(480) for x in range(640)])
    im.save(fake_png, format="PNG")

    fake_shell.write_text(
        "#!/bin/sh\n"
        "OUT=\"\"\n"
        "HAS_HEADLESS=0\n"
        "for arg in \"$@\"; do\n"
        "  case \"$arg\" in\n"
        "    --headless) HAS_HEADLESS=1 ;;\n"
        "    --headless=new) exit 9 ;;\n"
        "    --screenshot=*) OUT=\"${arg#--screenshot=}\" ;;\n"
        "  esac\n"
        "done\n"
        "[ \"$HAS_HEADLESS\" = \"1\" ] || exit 8\n"
        f"/bin/cp \"{fake_png}\" \"$OUT\"\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_shell.chmod(0o755)
    (pack_dir / "manifest.json").write_text(
        json.dumps({"pack_id": "pack-browser-shell", "version": "1.0.0", "entries": {"browser_bin": "shell/chrome-headless-shell"}}),
        encoding="utf-8",
    )
    pm._save_ledger({
        "schema_version": 1,
        "packs": {
            "pack-browser-shell": {
                "1.0.0": {
                    "version": "1.0.0",
                    "dir": str(pack_dir),
                    "sha256": "bs123",
                    "size_bytes": 100,
                    "entries": {"browser_bin": "shell/chrome-headless-shell"},
                }
            }
        },
    })

    out_png = tmp_path / "rendered.png"
    scratch_dir = tmp_path / "scratch"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    engine = runner._render_html_to_png(
        html_content="<html><body><h1>Hi</h1></body></html>",
        width=640,
        height=480,
        out_png=out_png,
        scratch_dir=scratch_dir,
        cancel_ev=threading.Event(),
    )
    assert engine == "portable_headless_shell"
    assert out_png.is_file() and out_png.stat().st_size > 512

