"""Pre-build all thick-client plugin packs across target platforms using fast domestic mirrors
and upload them uniformly to Tencent COS (leaving ZERO `.tar.gz` archives on server disk).

Usage:
    python -m backend.app.local_workshop.prebuild_cos_packs --data-dir /var/lib/acquisition-space --include-browser-shell
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile

from .demo_storage import get_workshop_cos_client, workshop_cos_prefix
from .packs import (
    DEFAULT_CLIENT_PLATFORMS,
    STANDARD_PACK_SPECS,
    bootstrap_host_packs,
    hydrate_catalog_from_cos,
    load_pack_catalog,
    sync_packs_to_cos,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Pre-build multi-platform thick-client packs and upload to COS.")
    parser.add_argument("--data-dir", type=Path, default=None, help="Backend data dir (uses temp dir if omitted)")
    parser.add_argument(
        "--platforms",
        default=",".join(DEFAULT_CLIENT_PLATFORMS),
        help="Comma-separated target client platforms (default: macos_arm64,macos_x64,windows_x64)",
    )
    parser.add_argument("--include-browser-shell", action="store_true", help="Also prebuild pack-browser-shell for all platforms")
    parser.add_argument("--force", action="store_true", help="Force rebuild even if already on COS")
    parser.add_argument("--keep-local", action="store_true", help="Keep local .tar.gz files after uploading to COS")
    args = parser.parse_args()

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

        platforms = [p.strip() for p in args.platforms.split(",") if p.strip()]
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
