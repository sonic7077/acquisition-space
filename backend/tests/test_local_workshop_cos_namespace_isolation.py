"""Unit tests for Tencent COS path namespace isolation and write/delete guardrails."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from backend.app.local_workshop.demo_storage import (
    S3CompatibleOssDemoStorage,
    get_workshop_cos_client,
    workshop_cos_prefix,
)
from backend.app.local_workshop import packs


def _clear_cos_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "WORKSHOP_DEMO_STORAGE",
        "WORKSHOP_OSS_BUCKET",
        "WORKSHOP_OSS_REGION",
        "WORKSHOP_OSS_ENDPOINT",
        "WORKSHOP_OSS_ACCESS_KEY",
        "WORKSHOP_OSS_SECRET_KEY",
        "WORKSHOP_OSS_PREFIX",
        "WORKSHOP_COS_NAMESPACE",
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


def test_default_prod_prefixes_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_cos_env(monkeypatch)
    monkeypatch.setenv("COS_BUCKET", "huokekongjian-lite-1303033034")
    monkeypatch.setenv("COS_SECRET_ID", "AKID_PROD_DEMO")
    monkeypatch.setenv("COS_SECRET_KEY", "SK_PROD_DEMO")

    assert workshop_cos_prefix("demos") == "workshop-demos"
    assert workshop_cos_prefix("plugin-packs") == "workshop-plugin-packs"
    assert workshop_cos_prefix("agent-installers") == "workshop-agent-installers"
    assert packs._cos_pack_catalog_key() == "workshop-plugin-packs/catalog.json"

    cos = get_workshop_cos_client()
    assert cos is not None
    assert cos.namespace == ""
    assert cos.allowed_write_prefix == ""
    assert cos.prefix == "workshop-demos"
    assert cos.make_object_key("skill-a", "demo.mp4") == "workshop-demos/skill-a/demo.mp4"


def test_test_namespace_routes_all_categories_under_workshop_test(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_cos_env(monkeypatch)
    monkeypatch.setenv("COS_BUCKET", "huoke-workshop-1303033034")
    monkeypatch.setenv("COS_SECRET_ID", "AKID_TEST_DEMO")
    monkeypatch.setenv("COS_SECRET_KEY", "SK_TEST_DEMO")
    monkeypatch.setenv("WORKSHOP_COS_NAMESPACE", "test")

    assert workshop_cos_prefix("demos") == "workshop-test-demos"
    assert workshop_cos_prefix("plugin-packs") == "workshop-test-plugin-packs"
    assert workshop_cos_prefix("agent-installers") == "workshop-test-agent-installers"
    assert packs._cos_pack_catalog_key() == "workshop-test-plugin-packs/catalog.json"

    cos = get_workshop_cos_client()
    assert cos is not None
    assert cos.namespace == "test"
    assert cos.allowed_write_prefix == "workshop-test-"
    assert cos.prefix == "workshop-test-demos"
    assert cos.make_object_key("skill-a", "demo.mp4") == "workshop-test-demos/skill-a/demo.mp4"
    desc = cos.describe()
    assert desc["namespace"] == "test"
    assert desc["allowed_write_prefix"] == "workshop-test-"


def test_namespace_write_and_delete_guardrails() -> None:
    cos = S3CompatibleOssDemoStorage(
        endpoint="",
        bucket="huoke-workshop-1303033034",
        access_key="AKID_TEST",
        secret_key="SK_TEST",
        region="ap-beijing",
        prefix="workshop-test-demos",
        namespace="test",
    )

    # Cross-namespace PUT must be rejected before any network request
    with patch("backend.app.local_workshop.demo_storage.urllib.request.urlopen") as mock_open:
        with pytest.raises(PermissionError, match="COS 路径隔离拦截"):
            cos.put_object("workshop-demos/skill-a/prod.mp4", b"bad")
        with pytest.raises(PermissionError, match="COS 路径隔离拦截"):
            cos.put_object("workshop-agent-installers/AcquisitionAgent-macOS-arm64.pkg", b"bad")
        mock_open.assert_not_called()

    # Cross-namespace DELETE (e.g. copied prod record deleted in test env) must be safely skipped
    with patch("backend.app.local_workshop.demo_storage.urllib.request.urlopen") as mock_open:
        cos.delete_object("skill-a", "prod.mp4", object_key="workshop-demos/skill-a/prod.mp4")
        mock_open.assert_not_called()

    # In-namespace DELETE is allowed to issue request
    with patch("backend.app.local_workshop.demo_storage.urllib.request.urlopen") as mock_open:
        cos.delete_object("skill-a", "test.mp4", object_key="workshop-test-demos/skill-a/test.mp4")
        mock_open.assert_called_once()


def test_sync_agent_installers_uses_namespaced_cos_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clear_cos_env(monkeypatch)
    monkeypatch.setenv("WORKSHOP_COS_NAMESPACE", "test")

    inst_dir = tmp_path / "agent-installers"
    inst_dir.mkdir(parents=True)
    pkg = inst_dir / "AcquisitionAgent-macOS-arm64.pkg"
    pkg.write_bytes(b"TEST-PKG-BINARY")

    uploaded_keys: list[str] = []

    class FakeCos:
        def head_object(self, key: str):
            return None

        def put_file(self, key: str, fpath: Path, *, content_type: str = ""):
            uploaded_keys.append(key)
            return {"object_key": key, "size_bytes": fpath.stat().st_size}

        def presign_get_url(self, key: str, *, expires_in: int = 3600, attachment_filename: str | None = None):
            return f"https://fake.cos/{key}"

    monkeypatch.setattr(packs, "get_workshop_cos_client", lambda data_dir=None: FakeCos())
    res = packs.sync_agent_installers_to_cos(tmp_path, force=True)
    assert res["ok"] is True
    assert "workshop-test-agent-installers/AcquisitionAgent-macOS-arm64.pkg" in uploaded_keys
    assert all(k.startswith("workshop-test-agent-installers/") for k in uploaded_keys)

    redir = packs.resolve_cos_agent_installer_redirect(tmp_path, "macos_arm64", local_file=pkg)
    assert redir == "https://fake.cos/workshop-test-agent-installers/AcquisitionAgent-macOS-arm64.pkg"
