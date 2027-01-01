"""Signed COS plugin entrypoint for `pack-pixel-jaycen` (`scripts/pixel_jaycen_entry.py:render`).

Invoked via thick-client `plugin.run_signed` with SHA-256 + manifest entrypoint verification.
Allows updating Jaycen v5 rendering orchestration via COS noarch pack without releasing a new Agent binary.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any


def render(ctx: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """Delegate authentic Jaycen v5 pixel video rendering through the verified SkillRunner context."""
    runner = ctx.get("runner")
    if runner is None or not hasattr(runner, "_op_render_pixel_video"):
        raise RuntimeError("缺少受控 SkillRunner 上下文，无法执行 Jaycen v5 签名渲染")
    return runner._op_render_pixel_video(
        str(ctx["job_id"]),
        dict(args or {}),
        Path(ctx["work_dir"]),
        Path(ctx["output_dir"]),
        ctx["cancel_ev"],
        progress_cb=ctx.get("progress_cb"),
    )
