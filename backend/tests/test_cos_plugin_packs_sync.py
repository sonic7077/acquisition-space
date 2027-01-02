"""Tests & full-delivery gate for thick-client plugin pack COS verification and auto-supplement."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import sys
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.local_workshop import prebuild_cos_packs as cos_gate  # noqa: E402


class _FakeCosClient:
    def __init__(self, objects: dict[str, bytes] | None = None):
        self.bucket = "fake-cos-bucket"
        self.objects: dict[str, bytes] = dict(objects or {})
        self.head_calls: list[str] = []

    def head_object(self, key: str) -> dict | None:
        self.head_calls.append(key)
        raw = self.objects.get(key)
        if raw is None:
            return None
        return {"exists": True, "object_key": key, "size_bytes": len(raw)}

    def get_object_bytes(self, key: str, **_kwargs) -> bytes | None:
        return self.objects.get(key)

    def put_object(self, key: str, payload: bytes, **_kwargs) -> None:
        self.objects[key] = bytes(payload)

    def put_file(self, key: str, path: Path, **_kwargs) -> None:
        self.objects[key] = Path(path).read_bytes()


def test_semver_constraint_matching():
    assert cos_gate.satisfies_semver_constraint("1.1.1", "^1.1.1")
    assert cos_gate.satisfies_semver_constraint("1.2.0", "^1.1.1")
    assert not cos_gate.satisfies_semver_constraint("1.1.0", "^1.1.1")
    assert not cos_gate.satisfies_semver_constraint("2.0.0", "^1.1.1")
    assert cos_gate.satisfies_semver_constraint("1.3.0", ">=1.3.0")


def test_repo_declared_pack_requirements_match_standard_specs():
    """Always verify in-repo pack_requirements semver constraints match STANDARD_PACK_SPECS."""
    errors = cos_gate.scan_declared_pack_requirements(repo_root=ROOT)
    assert errors == [], f"代码内包版本约束与 STANDARD_PACK_SPECS 不一致: {errors}"


def test_scan_declared_pack_requirements_catches_mismatch(tmp_path: Path):
    lw = tmp_path / "backend" / "app" / "local_workshop"
    lw.mkdir(parents=True)
    (lw / "timeline_bundler.py").write_text('REQS = {"pack-pixel-jaycen": "^1.2.0"}\n', encoding="utf-8")
    specs = {
        "pack-pixel-jaycen": {"default_version": "1.1.1", "arch_scoped": False, "optional_only": False}
    }
    errors = cos_gate.scan_declared_pack_requirements(repo_root=tmp_path, standard_specs=specs)
    assert len(errors) == 1
    assert "pack-pixel-jaycen" in errors[0]


def test_inspect_cos_pack_targets_detects_missing_outdated_and_size_mismatch():
    specs = {
        "pack-pixel-jaycen": {"default_version": "1.1.1", "arch_scoped": False, "optional_only": False},
        "pack-media-core": {"default_version": "1.0.0", "arch_scoped": True, "optional_only": False},
        "pack-asr-local": {"default_version": "1.0.0", "arch_scoped": True, "optional_only": True},
    }
    catalog = {
        "packs": {
            "pack-pixel-jaycen": {
                "latest_version": "1.1.0",
                "artifacts": {
                    "noarch": {
                        "version": "1.1.0",
                        "size_bytes": 10,
                        "cos_object_key": "workshop-plugin-packs/pack-pixel-jaycen/1.1.0/noarch/pack-pixel-jaycen-1.1.0-noarch.tar.gz",
                    }
                },
            },
            "pack-media-core": {
                "latest_version": "1.0.0",
                "artifacts": {
                    "windows_x64": {
                        "version": "1.0.0",
                        "size_bytes": 5,
                        "cos_object_key": "workshop-plugin-packs/pack-media-core/1.0.0/windows_x64/pack-media-core-1.0.0-windows_x64.tar.gz",
                    },
                    "macos_arm64": {
                        "version": "1.0.0",
                        "size_bytes": 99,
                        "cos_object_key": "workshop-plugin-packs/pack-media-core/1.0.0/macos_arm64/pack-media-core-1.0.0-macos_arm64.tar.gz",
                    },
                },
            },
            "pack-asr-local": {
                "latest_version": "1.0.0",
                "artifacts": {
                    "windows_x64": {
                        "version": "1.0.0",
                        "size_bytes": 4,
                        "cos_object_key": "workshop-plugin-packs/pack-asr-local/1.0.0/windows_x64/pack-asr-local-1.0.0-windows_x64.tar.gz",
                    }
                },
            },
        }
    }
    cos = _FakeCosClient(
        {
            "workshop-plugin-packs/pack-media-core/1.0.0/windows_x64/pack-media-core-1.0.0-windows_x64.tar.gz": b"12345",
            "workshop-plugin-packs/pack-asr-local/1.0.0/windows_x64/pack-asr-local-1.0.0-windows_x64.tar.gz": b"abcd",
        }
    )
    targets = cos_gate.build_expected_cos_pack_targets(specs, catalog, ["windows_x64", "macos_arm64"])
    results = cos_gate.inspect_cos_pack_targets(cos, catalog, targets, cos_pack_prefix="workshop-plugin-packs")
    by_key = {(r["pack_id"], r["platform"]): r for r in results}

    assert by_key[("pack-media-core", "windows_x64")]["ok"] is True
    assert by_key[("pack-asr-local", "windows_x64")]["ok"] is True
    assert by_key[("pack-pixel-jaycen", "noarch")]["ok"] is False
    assert "版本过旧" in by_key[("pack-pixel-jaycen", "noarch")]["reason"]
    assert by_key[("pack-media-core", "macos_arm64")]["ok"] is False
    assert "不存在" in by_key[("pack-media-core", "macos_arm64")]["reason"]


def test_verify_and_supplement_cos_packs_auto_heals_missing_and_preserves_siblings(tmp_path: Path):
    """End-to-end mocked check: outdated/missing pack is auto-built & uploaded to COS, then verified."""
    cos = _FakeCosClient(
        {
            "workshop-plugin-packs/pack-media-core/1.0.0/linux_x64/pack-media-core-1.0.0-linux_x64.tar.gz": b"linux-bin",
            "workshop-plugin-packs/pack-media-core/1.0.0/windows_x64/pack-media-core-1.0.0-windows_x64.tar.gz": b"win-bin",
        }
    )
    remote_catalog = {
        "packs": {
            "pack-pixel-jaycen": {
                "latest_version": "1.1.0",
                "artifacts": {
                    "noarch": {
                        "version": "1.1.0",
                        "size_bytes": 3,
                        "cos_object_key": "workshop-plugin-packs/pack-pixel-jaycen/1.1.0/noarch/pack-pixel-jaycen-1.1.0-noarch.tar.gz",
                    }
                },
            },
            "pack-media-core": {
                "latest_version": "1.0.0",
                "artifacts": {
                    "linux_x64": {
                        "version": "1.0.0",
                        "size_bytes": 9,
                        "cos_object_key": "workshop-plugin-packs/pack-media-core/1.0.0/linux_x64/pack-media-core-1.0.0-linux_x64.tar.gz",
                    },
                    "windows_x64": {
                        "version": "1.0.0",
                        "size_bytes": 7,
                        "cos_object_key": "workshop-plugin-packs/pack-media-core/1.0.0/windows_x64/pack-media-core-1.0.0-windows_x64.tar.gz",
                    },
                },
            },
        }
    }
    built_calls: list[tuple[str, str]] = []

    class _FakePacksModule:
        STANDARD_PACK_SPECS = {
            "pack-pixel-jaycen": {"default_version": "1.1.1", "arch_scoped": False, "optional_only": False},
            "pack-media-core": {"default_version": "1.0.0", "arch_scoped": True, "optional_only": False},
        }
        DEFAULT_CLIENT_PLATFORMS = ("windows_x64",)

        def _cos_pack_prefix(self) -> str:
            return "workshop-plugin-packs"

        def hydrate_catalog_from_cos(self, _data_dir: Path, **_kwargs) -> dict:
            return copy.deepcopy(remote_catalog)

        def save_pack_catalog(self, _data_dir: Path, cat: dict) -> None:
            remote_catalog.clear()
            remote_catalog.update(copy.deepcopy(cat))

        def _build_pixel_jaycen(self, _data_dir: Path, cat: dict, *, force: bool = False):
            assert force is True
            built_calls.append(("pack-pixel-jaycen", "noarch"))
            key = "workshop-plugin-packs/pack-pixel-jaycen/1.1.1/noarch/pack-pixel-jaycen-1.1.1-noarch.tar.gz"
            payload = b"jaycen-1.1.1-bytes"
            cos.put_object(key, payload)
            cat["packs"]["pack-pixel-jaycen"]["artifacts"]["noarch"] = {
                "version": "1.1.1",
                "size_bytes": len(payload),
                "cos_object_key": key,
            }
            return "built", {"pack_id": "pack-pixel-jaycen"}

        def sync_packs_to_cos(self, _data_dir: Path, **_kwargs) -> dict:
            return {"ok": True, "uploaded": ["pack-pixel-jaycen@1.1.1 (noarch)"]}

    res = cos_gate.verify_and_supplement_cos_packs(
        repo_root=tmp_path,
        platforms=["windows_x64"],
        cos_client_factory=lambda _d: cos,
        packs_module=_FakePacksModule(),
    )

    assert res["ok"] is True
    assert res["stage"] == "supplemented_and_verified"
    assert built_calls == [("pack-pixel-jaycen", "noarch")]
    assert res["supplemented"] == ["pack-pixel-jaycen@1.1.1 (noarch)"]
    # Sibling platform artifacts already on COS must remain preserved
    assert "linux_x64" in remote_catalog["packs"]["pack-media-core"]["artifacts"]
    assert remote_catalog["packs"]["pack-pixel-jaycen"]["latest_version"] == "1.1.1"


def test_all_thick_client_packs_present_on_cos_or_auto_supplement():
    """Full-delivery COS gate: verify all thick-client packs exist on COS at declared versions,
    and automatically download/build & upload any missing ones before passing."""
    if str(os.getenv("ACQUISITION_VERIFY_COS_PACKS") or "").strip().lower() not in ("1", "true", "yes"):
        pytest.skip("仅在全量交付门禁（ACQUISITION_VERIFY_COS_PACKS=1）时执行真实 COS 工具包校验与补充")

    result = cos_gate.verify_and_supplement_cos_packs(repo_root=ROOT)
    assert result.get("ok") is True, (
        "厚客户端工具包 COS 校验/自动补充失败：\n"
        + json.dumps(result, ensure_ascii=False, indent=2)
    )
