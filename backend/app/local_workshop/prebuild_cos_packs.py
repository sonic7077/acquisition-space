"""Pre-build, verify, and auto-supplement thick-client plugin packs on Tencent COS.

All thick-client archives live on Tencent COS (leaving ZERO `.tar.gz` archives on server disk).

Usage:
    # Full prebuild & sync
    python -m backend.app.local_workshop.prebuild_cos_packs --data-dir /var/lib/acquisition-space --include-browser-shell

    # Verify all declared pack versions exist on COS, auto-download/build & upload any missing ones
    python -m backend.app.local_workshop.prebuild_cos_packs --verify-and-sync
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import sys
import tempfile
from typing import Any

from . import packs as packs_mod
from .demo_storage import get_workshop_cos_client, workshop_cos_prefix
from .packs import (
    DEFAULT_CLIENT_PLATFORMS,
    STANDARD_PACK_SPECS,
    bootstrap_host_packs,
    hydrate_catalog_from_cos,
    load_pack_catalog,
    sync_packs_to_cos,
)

_PACK_REQ_RE = re.compile(r'["\'](pack-[a-z0-9-]+)["\']\s*:\s*["\']\s*([~^>=<]*\d+(?:\.\d+)*)\s*["\']')


def parse_semver(ver: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(ver or ""))
    return tuple(int(n) for n in nums) if nums else (0,)


def satisfies_semver_constraint(actual_ver: str, constraint: str) -> bool:
    raw = str(constraint or "").strip()
    if not raw or raw == "*":
        return True
    actual = parse_semver(actual_ver)
    req = parse_semver(raw)
    if raw.startswith("^"):
        if actual < req:
            return False
        if req and req[0] > 0 and actual[0] != req[0]:
            return False
        return True
    if raw.startswith(">="):
        return actual >= req
    if raw.startswith(">"):
        return actual > req
    if raw.startswith("<="):
        return actual <= req
    if raw.startswith("<"):
        return actual < req
    if raw.startswith("=="):
        return actual == req
    return actual >= req


def scan_declared_pack_requirements(
    repo_root: Path | None = None,
    standard_specs: dict[str, dict[str, Any]] | None = None,
) -> list[str]:
    """Ensure every semver constraint under backend/app/local_workshop is satisfied by STANDARD_PACK_SPECS."""
    root = Path(repo_root).resolve() if repo_root is not None else Path(__file__).resolve().parents[3]
    specs = STANDARD_PACK_SPECS if standard_specs is None else standard_specs
    errors: list[str] = []
    lw_dir = root / "backend" / "app" / "local_workshop"
    if not lw_dir.is_dir():
        return errors
    for py_file in sorted(lw_dir.rglob("*.py")):
        try:
            text = py_file.read_text(encoding="utf-8")
        except OSError:
            continue
        for match in _PACK_REQ_RE.finditer(text):
            pack_id, constraint = match.group(1), match.group(2)
            spec = specs.get(pack_id)
            if not spec:
                continue
            declared = str(spec.get("default_version") or "").strip()
            if declared and not satisfies_semver_constraint(declared, constraint):
                rel = py_file.relative_to(root)
                errors.append(
                    f"{rel}: 要求 {pack_id} {constraint}，但 STANDARD_PACK_SPECS.default_version 为 {declared}"
                )
    return errors


def build_expected_cos_pack_targets(
    standard_specs: dict[str, dict[str, Any]],
    catalog: dict[str, Any],
    platforms: list[str] | tuple[str, ...],
) -> list[dict[str, Any]]:
    targets: list[dict[str, Any]] = []
    cat_packs = catalog.get("packs") if isinstance(catalog, dict) else {}
    if not isinstance(cat_packs, dict):
        cat_packs = {}
    for pack_id, spec in standard_specs.items():
        want_ver = str(spec.get("default_version") or "1.0.0").strip()
        arch_scoped = bool(spec.get("arch_scoped", True))
        optional_only = bool(spec.get("optional_only", False))
        if not arch_scoped:
            plat_list = ["noarch"]
            required = not optional_only
        elif not optional_only:
            plat_list = list(platforms)
            required = True
        else:
            existing_arts = (cat_packs.get(pack_id) or {}).get("artifacts") or {}
            plat_list = sorted(str(k) for k in existing_arts.keys() if str(k).strip())
            required = False
        for plat_key in plat_list:
            targets.append(
                {
                    "pack_id": pack_id,
                    "platform": plat_key,
                    "expected_version": want_ver,
                    "required": required,
                    "optional_only": optional_only,
                }
            )
    return targets


def inspect_cos_pack_targets(
    cos: Any,
    catalog: dict[str, Any],
    targets: list[dict[str, Any]],
    *,
    cos_pack_prefix: str | None = None,
) -> list[dict[str, Any]]:
    prefix = cos_pack_prefix or packs_mod._cos_pack_prefix()
    cat_packs = catalog.get("packs") if isinstance(catalog, dict) else {}
    if not isinstance(cat_packs, dict):
        cat_packs = {}

    def _check_one(target: dict[str, Any]) -> dict[str, Any]:
        pid = target["pack_id"]
        plat = target["platform"]
        want_ver = target["expected_version"]
        pack_entry = cat_packs.get(pid) if isinstance(cat_packs.get(pid), dict) else {}
        arts = pack_entry.get("artifacts") if isinstance(pack_entry.get("artifacts"), dict) else {}
        art = arts.get(plat) if isinstance(arts.get(plat), dict) else None
        expected_key = f"{prefix}/{pid}/{want_ver}/{plat}/{pid}-{want_ver}-{plat}.tar.gz"

        if not art:
            head = cos.head_object(expected_key)
            if head and head.get("exists") and int(head.get("size_bytes") or 0) > 0:
                return {
                    **target,
                    "ok": False,
                    "reason": f"catalog.json 缺少 {pid}@{want_ver} ({plat}) 元数据（COS 对象已存在，需同步 catalog）",
                    "object_key": expected_key,
                    "cos_exists": True,
                }
            return {
                **target,
                "ok": False,
                "reason": f"COS 与 catalog.json 均缺少 {pid}@{want_ver} ({plat})",
                "object_key": expected_key,
                "cos_exists": False,
            }

        art_ver = str(art.get("version") or "").strip()
        if parse_semver(art_ver) < parse_semver(want_ver):
            return {
                **target,
                "ok": False,
                "reason": f"COS catalog 版本过旧（当前 {art_ver or 'none'} < 要求 {want_ver}）",
                "object_key": expected_key,
                "actual_version": art_ver,
                "cos_exists": False,
            }

        obj_key = str(art.get("cos_object_key") or "").strip() or expected_key
        head = cos.head_object(obj_key)
        if not head or not head.get("exists") or int(head.get("size_bytes") or 0) <= 0:
            return {
                **target,
                "ok": False,
                "reason": f"COS 对象不存在或为空（key={obj_key}）",
                "object_key": obj_key,
                "actual_version": art_ver,
                "cos_exists": False,
            }

        cat_size = int(art.get("size_bytes") or 0)
        head_size = int(head.get("size_bytes") or 0)
        if cat_size > 0 and head_size != cat_size:
            return {
                **target,
                "ok": False,
                "reason": f"COS 对象大小与 catalog 不一致（cos={head_size}, catalog={cat_size}）",
                "object_key": obj_key,
                "actual_version": art_ver,
                "cos_exists": True,
            }

        latest_ver = str(pack_entry.get("latest_version") or "").strip()
        if latest_ver and parse_semver(latest_ver) < parse_semver(want_ver):
            return {
                **target,
                "ok": False,
                "reason": f"catalog latest_version 过旧（{latest_ver} < {want_ver}）",
                "object_key": obj_key,
                "actual_version": art_ver,
                "cos_exists": True,
            }

        return {
            **target,
            "ok": True,
            "reason": "ok",
            "object_key": obj_key,
            "actual_version": art_ver,
            "size_bytes": head_size,
            "cos_exists": True,
        }

    if not targets:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
        return list(pool.map(_check_one, targets))


def supplement_missing_cos_packs(
    data_dir: Path,
    catalog: dict[str, Any],
    missing_items: list[dict[str, Any]],
    *,
    packs_module: Any = None,
) -> dict[str, Any]:
    """Download/build ONLY missing or outdated pack entries and upload them + catalog.json to COS."""
    pm = packs_mod if packs_module is None else packs_module
    built: list[str] = []
    warnings: list[str] = []

    # 1. Remove stale/broken descriptors only for missing entries while preserving all other valid artifacts
    for item in missing_items:
        pid = item["pack_id"]
        plat = item["platform"]
        want_ver = item["expected_version"]
        pack_entry = (catalog.get("packs") or {}).get(pid)
        if not isinstance(pack_entry, dict):
            continue
        pack_entry["latest_version"] = want_ver
        arts = pack_entry.setdefault("artifacts", {})
        if isinstance(arts, dict):
            arts.pop(plat, None)

    pm.save_pack_catalog(data_dir, catalog)

    # 2. If COS already holds the exact binary and only catalog.json missed it, hydrate metadata first
    remaining: list[dict[str, Any]] = []
    for item in missing_items:
        if item.get("cos_exists"):
            catalog = pm.hydrate_catalog_from_cos(
                data_dir,
                pack_id=item["pack_id"],
                platform_key=item["platform"],
            )
            arts = ((catalog.get("packs") or {}).get(item["pack_id"]) or {}).get("artifacts") or {}
            art = arts.get(item["platform"])
            if art and parse_semver(str(art.get("version") or "0")) >= parse_semver(item["expected_version"]):
                built.append(f"{item['pack_id']}@{item['expected_version']} ({item['platform']}) [hydrated]")
                continue
        remaining.append(item)

    # 3. Download/build each truly missing pack artifact
    for item in remaining:
        pid = item["pack_id"]
        plat = item["platform"]
        want_ver = item["expected_version"]
        status = "warning"
        info: Any = f"未知工具包 {pid}"
        if pid == "pack-media-core":
            status, info = pm._build_media_core_for_platform(
                data_dir, catalog, plat, force=True, allow_remote_fetch=True
            )
        elif pid == "pack-browser-shell":
            status, info = pm._build_browser_shell_for_platform(
                data_dir, catalog, plat, force=True, allow_remote_fetch=True
            )
        elif pid == "pack-fonts-cjk":
            status, info = pm._build_fonts_cjk(data_dir, catalog, force=True)
        elif pid == "pack-fonts-web":
            status, info = pm._build_fonts_web(data_dir, catalog, force=True)
        elif pid == "pack-audio-assets":
            status, info = pm._build_audio_assets(data_dir, catalog, force=True)
        elif pid == "pack-web-render":
            status, info = pm._build_web_render(data_dir, catalog, force=True)
        elif pid == "pack-pixel-jaycen":
            status, info = pm._build_pixel_jaycen(data_dir, catalog, force=True)
        elif pid == "pack-asr-local":
            status, info = pm._build_asr_local_for_platform(data_dir, catalog, plat, force=True)

        if status == "built":
            built.append(f"{pid}@{want_ver} ({plat})")
        else:
            warnings.append(f"{pid}@{want_ver} ({plat}): {status} - {info}")

    pm.save_pack_catalog(data_dir, catalog)
    sync_res = pm.sync_packs_to_cos(data_dir, force=False, prune_local_after_upload=True)
    return {"built": built, "warnings": warnings, "sync": sync_res}


def verify_and_supplement_cos_packs(
    *,
    repo_root: Path | None = None,
    platforms: list[str] | tuple[str, ...] | None = None,
    check_only: bool = False,
    cos_client_factory: Any = None,
    packs_module: Any = None,
) -> dict[str, Any]:
    """Verify all declared thick-client packs on COS and auto-download/upload any missing ones."""
    pm = packs_mod if packs_module is None else packs_module
    get_cos = get_workshop_cos_client if cos_client_factory is None else cos_client_factory

    req_errors = scan_declared_pack_requirements(repo_root=repo_root, standard_specs=pm.STANDARD_PACK_SPECS)
    if req_errors:
        return {"ok": False, "stage": "code_version_consistency", "errors": req_errors}

    eff_platforms = list(platforms or pm.DEFAULT_CLIENT_PLATFORMS)
    cos_prefix = pm._cos_pack_prefix()

    with tempfile.TemporaryDirectory(prefix="acq-cos-pack-gate-") as td:
        data_dir = Path(td)
        cos = get_cos(data_dir)
        if cos is None:
            raise RuntimeError(
                "COS 未配置，无法校验厚客户端工具包（请配置 COS_BUCKET / COS_REGION / COS_SECRET_ID / COS_SECRET_KEY "
                "或 WORKSHOP_COS_PRIVATE_CONFIG）。"
            )

        catalog = pm.hydrate_catalog_from_cos(data_dir)
        targets = build_expected_cos_pack_targets(pm.STANDARD_PACK_SPECS, catalog, eff_platforms)
        first_results = inspect_cos_pack_targets(cos, catalog, targets, cos_pack_prefix=cos_prefix)
        missing_required = [r for r in first_results if not r["ok"] and r["required"]]
        missing_optional = [r for r in first_results if not r["ok"] and not r["required"]]

        if not missing_required and not missing_optional:
            return {
                "ok": True,
                "stage": "verified",
                "bucket": getattr(cos, "bucket", ""),
                "prefix": cos_prefix,
                "checked": len(first_results),
                "supplemented": [],
                "uploaded": [],
                "warnings": [],
                "results": first_results,
            }

        if check_only:
            return {
                "ok": len(missing_required) == 0,
                "stage": "check_only",
                "bucket": getattr(cos, "bucket", ""),
                "prefix": cos_prefix,
                "checked": len(first_results),
                "missing_required": missing_required,
                "missing_optional": missing_optional,
                "results": first_results,
            }

        heal_res = supplement_missing_cos_packs(
            data_dir,
            catalog,
            [*missing_required, *missing_optional],
            packs_module=pm,
        )

    # Fresh second-pass COS HEAD verification
    with tempfile.TemporaryDirectory(prefix="acq-cos-pack-verify-") as td2:
        data_dir2 = Path(td2)
        cos2 = get_cos(data_dir2)
        if cos2 is None:
            raise RuntimeError("二次复核时 COS 客户端初始化失败")
        catalog2 = pm.hydrate_catalog_from_cos(data_dir2)
        targets2 = build_expected_cos_pack_targets(pm.STANDARD_PACK_SPECS, catalog2, eff_platforms)
        second_results = inspect_cos_pack_targets(cos2, catalog2, targets2, cos_pack_prefix=cos_prefix)
        still_missing_req = [r for r in second_results if not r["ok"] and r["required"]]
        still_missing_opt = [r for r in second_results if not r["ok"] and not r["required"]]

        if still_missing_req:
            return {
                "ok": False,
                "stage": "post_heal_verify",
                "bucket": getattr(cos2, "bucket", ""),
                "prefix": cos_prefix,
                "missing_required": still_missing_req,
                "missing_optional": still_missing_opt,
                "heal": heal_res,
                "results": second_results,
            }

        return {
            "ok": True,
            "stage": "supplemented_and_verified",
            "bucket": getattr(cos2, "bucket", ""),
            "prefix": cos_prefix,
            "checked": len(second_results),
            "supplemented": heal_res["built"],
            "uploaded": (heal_res.get("sync") or {}).get("uploaded") or [],
            "warnings": heal_res["warnings"] + [m["reason"] for m in still_missing_opt],
            "results": second_results,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pre-build/verify multi-platform thick-client packs on COS.")
    parser.add_argument("--data-dir", type=Path, default=None, help="Backend data dir (uses temp dir if omitted)")
    parser.add_argument(
        "--platforms",
        default=",".join(DEFAULT_CLIENT_PLATFORMS),
        help="Comma-separated target client platforms (default: macos_arm64,macos_x64,windows_x64)",
    )
    parser.add_argument("--include-browser-shell", action="store_true", help="Also prebuild pack-browser-shell for all platforms")
    parser.add_argument("--force", action="store_true", help="Force rebuild even if already on COS")
    parser.add_argument("--keep-local", action="store_true", help="Keep local .tar.gz files after uploading to COS")
    parser.add_argument(
        "--verify-and-sync",
        action="store_true",
        help="Verify all declared thick-client packs on COS and auto-download/upload any missing ones",
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="With --verify-and-sync, check COS existence without uploading missing packs",
    )
    args = parser.parse_args(argv)
    platforms = [p.strip() for p in args.platforms.split(",") if p.strip()]

    if args.verify_and_sync:
        try:
            result = verify_and_supplement_cos_packs(
                platforms=platforms,
                check_only=bool(args.check_only),
            )
        except Exception as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get("ok") else 1

    temp_ctx = None
    if args.data_dir is None:
        temp_ctx = tempfile.TemporaryDirectory(prefix="prebuild-cos-packs-")
        data_dir = Path(temp_ctx.name)
    else:
        data_dir = args.data_dir.expanduser().resolve()

    try:
        cos = get_workshop_cos_client(data_dir)
        if cos is None:
            print("ERROR: COS 未配置（请先加载 WORKSHOP_OSS_* 环境变量），无法上传工具包至 COS。", file=sys.stderr)
            return 2

        print(f"[1/3] Hydrating existing catalog from COS ({cos.bucket}/{workshop_cos_prefix('plugin-packs')})...")
        hydrate_catalog_from_cos(data_dir)

        print(f"[2/3] Building missing/outdated packs for platforms={platforms} (browser_shell={args.include_browser_shell})...")
        res = bootstrap_host_packs(
            data_dir,
            force=args.force,
            target_platforms=platforms,
            include_cross_platform=True,
            include_browser_shell=args.include_browser_shell,
            allow_remote_fetch=True,
        )
        print(f"      built={len(res.get('built') or [])} skipped={len(res.get('skipped') or [])} warnings={len(res.get('warnings') or [])}")
        for w in res.get("warnings") or []:
            print(f"      [WARN] {w}")

        print("[3/3] Syncing all packs + catalog.json to COS & pruning local tarballs...")
        sync_res = sync_packs_to_cos(
            data_dir,
            force=args.force,
            prune_local_after_upload=not args.keep_local,
        )
        cat = load_pack_catalog(data_dir)
        summary = {}
        for pid, spec in STANDARD_PACK_SPECS.items():
            arts = ((cat.get("packs") or {}).get(pid) or {}).get("artifacts") or {}
            summary[pid] = {
                pl: {
                    "version": a.get("version"),
                    "size_mb": round((a.get("size_bytes") or 0) / (1024 * 1024), 2),
                    "storage_mode": a.get("storage_mode"),
                    "cos_object_key": a.get("cos_object_key"),
                }
                for pl, a in sorted(arts.items())
            }
        print(json.dumps({"ok": True, "sync": sync_res, "catalog_summary": summary}, ensure_ascii=False, indent=2))
        return 0
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
