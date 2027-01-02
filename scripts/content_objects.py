"""Shared content-drawn vector object validator, speech-anchor synchronizer, and 16-bit pixel rasterizer.

Used uniformly by Pixel (Jaycen v5) and Lanshu (HyperFrames) so every video style can draw
original copy-specific objects (with articulated parts, motion tracks, and directional links)
strictly grounded in the script rather than relying on hardcoded demo icons or fixed templates.
"""
from __future__ import annotations

import math
import re
from typing import Any

import numpy as np
from PIL import Image, ImageDraw

def _load_flat_validators():
    """Lazy-load flat_runtime storyboard validators so thick clients can import
    `render_pixel_object_sprite` from standalone `pack-pixel-jaycen` without `flat_runtime`.
    """
    try:
        from .flat_runtime import (
            AnchorResolutionError,
            _fit_track_to_remaining,
            check_component,
            check_motion_track,
            normalize_layer,
            resolve_spoken_anchors,
            sanitize_component,
            sanitize_motion_track,
        )
    except ImportError:
        from flat_runtime import (  # type: ignore
            AnchorResolutionError,
            _fit_track_to_remaining,
            check_component,
            check_motion_track,
            normalize_layer,
            resolve_spoken_anchors,
            sanitize_component,
            sanitize_motion_track,
        )
    return (
        AnchorResolutionError,
        _fit_track_to_remaining,
        check_component,
        check_motion_track,
        normalize_layer,
        resolve_spoken_anchors,
        sanitize_component,
        sanitize_motion_track,
    )


PIXEL_PALETTES: dict[str, dict[str, tuple[int, int, int]]] = {
    "arcade": {
        "ink": (28, 22, 24),
        "white": (248, 238, 214),
        "teal": (44, 178, 168),
        "gold": (246, 198, 72),
        "coral": (228, 92, 74),
        "sky": (92, 182, 238),
    },
    "console": {
        "ink": (16, 26, 36),
        "white": (228, 246, 250),
        "teal": (68, 228, 206),
        "gold": (248, 204, 86),
        "coral": (244, 104, 96),
        "sky": (96, 194, 252),
    },
    "quest": {
        "ink": (34, 24, 20),
        "white": (250, 242, 220),
        "teal": (52, 184, 158),
        "gold": (248, 196, 68),
        "coral": (224, 94, 72),
        "sky": (104, 186, 236),
    },
}

_PATH_TOKEN_RE = re.compile(r"[MLQCZmlqcz]|[-+]?(?:\d+(?:\.\d+)?|\.\d+)")


def validate_and_sync_beat_objects(
    raw_objects: Any,
    beat_captions: list[dict[str, Any] | list[Any] | tuple[Any, ...]],
    beat_start: float,
    beat_end: float,
    *,
    min_items: int = 2,
    max_items: int = 3,
    allow_reorder: bool = False,
    fallback_pacing: bool = False,
) -> list[dict[str, Any]]:
    """Validate bespoke copy-drawn objects and bind each object's `at` offset to its spoken anchor."""
    (
        AnchorResolutionError,
        _fit_track_to_remaining,
        check_component,
        check_motion_track,
        _normalize_layer,
        resolve_spoken_anchors,
        sanitize_component,
        sanitize_motion_track,
    ) = _load_flat_validators()
    if not isinstance(raw_objects, list) or not min_items <= len(raw_objects) <= max_items:
        raise ValueError(f"object_scene 需要 {min_items} 至 {max_items} 个有原文依据的绘制物件")

    b_start = float(beat_start)
    b_end = max(b_start + 0.4, float(beat_end))
    beat_dur = b_end - b_start

    # Pass 1: validate structure, vector layers, tracks, and links before anchor resolution
    prepared: list[dict[str, Any]] = []
    for idx, raw_item in enumerate(raw_objects, 1):
        if not isinstance(raw_item, dict):
            raise ValueError(f"第{idx}物件格式无效")
        motion = str(raw_item.get("motion") or "rise").strip()
        if motion not in ("rise", "slide", "swing", "pulse"):
            motion = "rise"
        label = str(raw_item.get("label") or "").strip()[:10]
        anchor = str(raw_item.get("anchor") or "").strip()
        if not label or not anchor:
            raise ValueError(f"第{idx}物件缺少短标签（≤10字）或原文锚点")

        item = dict(raw_item)
        item["label"] = label
        item["anchor"] = anchor
        item["motion"] = motion
        # Deep-copy layers so sanitize_component + check_component normalize cleanly
        if isinstance(item.get("layers"), list):
            item["layers"] = [list(ly) if isinstance(ly, (list, tuple)) else ly for ly in item["layers"]]
        if isinstance(item.get("parts"), list):
            item["parts"] = [dict(p) if isinstance(p, dict) else p for p in item["parts"]]

        item = sanitize_component(item)

        try:
            check_component(item)
        except ValueError as exc:
            raise ValueError(f"第{idx}物件：{exc}") from None

        if "track" in item:
            item["track"] = sanitize_motion_track(item["track"])
            try:
                check_motion_track(item["track"])
            except ValueError as exc:
                raise ValueError(f"第{idx}物件：{exc}") from None

        if "link_to" in item:
            target = item["link_to"]
            if type(target) is not int or not 1 <= target <= len(raw_objects) or target == idx:
                raise ValueError(f"第{idx}物件连线必须指向本镜另一物件（1..{len(raw_objects)}）")
        prepared.append(item)

    # Pass 2: align anchors against beat captions (handles boundary-split captions, punctuation & compact stems)
    try:
        resolved, order = resolve_spoken_anchors(
            [it["anchor"] for it in prepared],
            beat_captions,
            b_start,
            b_end,
            allow_reorder=allow_reorder,
            fallback_pacing=fallback_pacing,
        )
    except AnchorResolutionError as exc:
        preview_hint = f"（该时段实际口播：「{exc.speech_preview}」）" if exc.speech_preview else ""
        raise ValueError(
            f"第{exc.index}物件锚点「{exc.anchor}」未按顺序出现在 {b_start:g}–{b_end:g} 秒口播原话中，"
            f"请按顺序逐字摘取{preview_hint}"
        ) from None

    old_to_new = {old_i + 1: new_i + 1 for new_i, old_i in enumerate(order)}
    ordered_items = [prepared[old_i] for old_i in order]
    if order != list(range(len(prepared))):
        for it in ordered_items:
            if "link_to" in it and isinstance(it["link_to"], int) and it["link_to"] in old_to_new:
                it["link_to"] = old_to_new[it["link_to"]]

    validated: list[dict[str, Any]] = []
    prev_at = 0.0
    for idx, (item, info) in enumerate(zip(ordered_items, resolved), 1):
        at_rel = float(info["at"])
        remaining_ms = max(0, round((beat_dur - at_rel) * 1000))

        if fallback_pacing:
            req_tracks = ([item["track"]] if "track" in item else []) + [
                p["track"] for p in (item.get("parts") or []) if isinstance(p, dict) and p.get("track")
            ]
            min_need = max((100 * (len(tr) - 1) for tr in req_tracks if len(tr) >= 2), default=0)
            if min_need and remaining_ms < min_need:
                min_at = prev_at + (0.05 if idx > 1 else 0.0)
                target_at = max(min_at, round(beat_dur - (min_need + 60) / 1000.0, 3))
                if target_at < at_rel:
                    at_rel = round(max(0.0, target_at), 3)
                    remaining_ms = max(0, round((beat_dur - at_rel) * 1000))

        if "track" in item:
            fitted_tr = _fit_track_to_remaining(
                item["track"],
                remaining_ms,
                allow_compact=fallback_pacing,
                too_short_error=f"第{idx}物件动作超出本镜剩余时间（仅剩 {remaining_ms}ms），请提前锚点或精简关键帧",
            )
            if fitted_tr:
                item["track"] = fitted_tr
            else:
                item.pop("track", None)

        if item.get("parts"):
            fitted_parts: list[dict[str, Any]] = []
            for p_no, part in enumerate(item["parts"], 1):
                fitted_tr = _fit_track_to_remaining(
                    part["track"],
                    remaining_ms,
                    allow_compact=fallback_pacing,
                    too_short_error=f"第{idx}物件第{p_no}部件动作仅剩 {remaining_ms}ms，需提前锚点或减少关键帧",
                )
                if fitted_tr:
                    fitted_parts.append({**part, "track": fitted_tr})
            if fitted_parts:
                item["parts"] = fitted_parts
            else:
                item.pop("parts", None)

        prev_at = at_rel
        out_entry: dict[str, Any] = {
            "label": item["label"],
            "anchor": item["anchor"],
            "at": round(at_rel, 3),
            "motion": item["motion"],
            "layers": item["layers"],
        }
        if item.get("parts"):
            out_entry["parts"] = item["parts"]
        if "track" in item:
            out_entry["track"] = item["track"]
        if "link_to" in item:
            out_entry["link_to"] = item["link_to"]
        validated.append(out_entry)

    return validated


def interpolate_track(track: list[list[int]] | None, elapsed_ms: float) -> tuple[float, float, float]:
    """Piecewise-linear interpolation of [[ms, dx, dy, angle_deg], ...] -> (dx, dy, angle_deg)."""
    if not track:
        return 0.0, 0.0, 0.0
    t_ms = max(0.0, float(elapsed_ms))
    if t_ms <= track[0][0]:
        return float(track[0][1]), float(track[0][2]), float(track[0][3])
    for a, b in zip(track, track[1:]):
        if t_ms <= b[0]:
            span = max(1.0, float(b[0] - a[0]))
            u = (t_ms - a[0]) / span
            # Smoothstep easing for lively mechanical/organic movement
            u = u * u * (3.0 - 2.0 * u)
            return (
                a[1] + (b[1] - a[1]) * u,
                a[2] + (b[2] - a[2]) * u,
                a[3] + (b[3] - a[3]) * u,
            )
    last = track[-1]
    return float(last[1]), float(last[2]), float(last[3])


def parse_normalized_path_subpaths(d_str: str, *, curve_steps: int = 10) -> list[tuple[list[tuple[float, float]], bool]]:
    """Parse normalized bounded M/L/Q/C/Z path into list of (points_in_0_100, is_closed)."""
    tokens = _PATH_TOKEN_RE.findall(str(d_str or ""))
    subpaths: list[tuple[list[tuple[float, float]], bool]] = []
    pts: list[tuple[float, float]] = []
    cx = cy = sx = sy = 0.0
    cmd = ""
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.isalpha():
            cmd = tok.upper()
            i += 1
        if cmd == "Z":
            if pts:
                subpaths.append((pts, True))
                pts = []
            cx, cy = sx, sy
            cmd = ""
        elif cmd == "M" and i + 1 < len(tokens):
            if pts:
                subpaths.append((pts, False))
            cx, cy = float(tokens[i]), float(tokens[i + 1])
            sx, sy = cx, cy
            pts = [(cx, cy)]
            i += 2
            cmd = "L"
        elif cmd == "L" and i + 1 < len(tokens):
            nx, ny = float(tokens[i]), float(tokens[i + 1])
            pts.append((nx, ny))
            cx, cy = nx, ny
            i += 2
        elif cmd == "Q" and i + 3 < len(tokens):
            qx, qy = float(tokens[i]), float(tokens[i + 1])
            nx, ny = float(tokens[i + 2]), float(tokens[i + 3])
            for step in range(1, curve_steps + 1):
                u = step / curve_steps
                inv = 1.0 - u
                px = inv * inv * cx + 2.0 * inv * u * qx + u * u * nx
                py = inv * inv * cy + 2.0 * inv * u * qy + u * u * ny
                pts.append((px, py))
            cx, cy = nx, ny
            i += 4
        elif cmd == "C" and i + 5 < len(tokens):
            x1, y1 = float(tokens[i]), float(tokens[i + 1])
            x2, y2 = float(tokens[i + 2]), float(tokens[i + 3])
            nx, ny = float(tokens[i + 4]), float(tokens[i + 5])
            for step in range(1, curve_steps + 1):
                u = step / curve_steps
                inv = 1.0 - u
                px = (inv ** 3) * cx + 3 * (inv ** 2) * u * x1 + 3 * inv * (u ** 2) * x2 + (u ** 3) * nx
                py = (inv ** 3) * cy + 3 * (inv ** 2) * u * y1 + 3 * inv * (u ** 2) * y2 + (u ** 3) * ny
                pts.append((px, py))
            cx, cy = nx, ny
            i += 6
        else:
            i += 1
    if pts:
        subpaths.append((pts, False))
    return subpaths


def _transform_points(
    pts: list[tuple[float, float]],
    dx: float,
    dy: float,
    angle_deg: float,
    pivot_x: float,
    pivot_y: float,
    scale: float,
    pad: float,
) -> list[tuple[int, int]]:
    rad = math.radians(angle_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    out: list[tuple[int, int]] = []
    for px, py in pts:
        rx = px - pivot_x
        ry = py - pivot_y
        tx = rx * cos_a - ry * sin_a + pivot_x + dx
        ty = rx * sin_a + ry * cos_a + pivot_y + dy
        out.append((int(round(pad + tx * scale)), int(round(pad + ty * scale))))
    return out


def render_pixel_object_sprite(
    obj: dict[str, Any],
    box_size: int,
    local_t: float,
    *,
    variant: str = "arcade",
    outline_color: tuple[int, int, int] = (18, 20, 30),
) -> Image.Image:
    """Rasterize a bounded vector `object_scene` component into a crisp 16-bit RGBA pixel sprite with 1px outline."""
    size = max(32, int(box_size))
    pad = 4.0
    scale = (size - pad * 2.0) / 100.0
    palette = PIXEL_PALETTES.get(variant, PIXEL_PALETTES["arcade"])
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    layers = obj.get("layers") or []
    elapsed_ms = max(0.0, float(local_t) * 1000.0)
    # Build per-layer transform map from articulated `parts` or object-level `track`
    layer_xform: dict[int, tuple[float, float, float, float, float]] = {}
    if obj.get("parts"):
        for part in obj["parts"]:
            px, py = float(part["pivot"][0]), float(part["pivot"][1])
            dx, dy, ang = interpolate_track(part.get("track"), elapsed_ms)
            for l_idx in part.get("layers") or []:
                layer_xform[int(l_idx)] = (dx, dy, ang, px, py)
    elif obj.get("track"):
        dx, dy, ang = interpolate_track(obj.get("track"), elapsed_ms)
        for l_idx in range(1, len(layers) + 1):
            layer_xform[l_idx] = (dx, dy, ang, 50.0, 50.0)

    # Subtle ambient pixel motion after arrival
    motion = str(obj.get("motion") or "rise")
    amb_dx = amb_dy = amb_ang = 0.0
    if motion == "swing":
        amb_ang = 3.2 * math.sin(local_t * 3.4)
    elif motion == "pulse":
        amb_dy = -1.6 * abs(math.sin(local_t * 3.2))
    elif motion == "rise":
        amb_dy = -1.2 * math.sin(local_t * 2.6)

    for idx_1, layer in enumerate(layers, 1):
        if not isinstance(layer, (list, tuple)) or len(layer) != 2:
            continue
        color_tok, d_str = str(layer[0]), str(layer[1])
        rgb = palette.get(color_tok, palette["gold"])
        fill_rgba = (rgb[0], rgb[1], rgb[2], 255)
        dx, dy, ang, piv_x, piv_y = layer_xform.get(idx_1, (0.0, 0.0, 0.0, 50.0, 50.0))
        dx += amb_dx
        dy += amb_dy
        ang += amb_ang

        for pts, is_closed in parse_normalized_path_subpaths(d_str):
            if len(pts) < 2:
                continue
            pix_pts = _transform_points(pts, dx, dy, ang, piv_x, piv_y, scale, pad)
            if is_closed and len(pix_pts) >= 3:
                draw.polygon(pix_pts, fill=fill_rgba)
            else:
                draw.line(pix_pts, fill=fill_rgba, width=max(2, int(round(scale * 4.5))))

    # Fast crisp 1px pixel-art silhouette outline around rendered pixels (pure NumPy 4-neighbor dilation)
    arr = np.array(canvas, dtype=np.uint8)
    alpha = arr[:, :, 3] > 128
    if alpha.any():
        dilated = alpha.copy()
        dilated[1:, :] |= alpha[:-1, :]
        dilated[:-1, :] |= alpha[1:, :]
        dilated[:, 1:] |= alpha[:, :-1]
        dilated[:, :-1] |= alpha[:, 1:]
        border = dilated & (~alpha)
        arr[border, 0] = outline_color[0]
        arr[border, 1] = outline_color[1]
        arr[border, 2] = outline_color[2]
        arr[border, 3] = 255
        # Subtle crisp 1px pixel top-edge highlight on light surfaces
        top_edge = alpha.copy()
        top_edge[1:, :] &= (~alpha[:-1, :])
        top_edge[0, :] = False
        hi_mask = top_edge & (arr[:, :, 0].astype(np.int16) + arr[:, :, 1].astype(np.int16) + arr[:, :, 2].astype(np.int16) > 180)
        arr[hi_mask, 0] = np.minimum(255, arr[hi_mask, 0].astype(np.int16) + 28).astype(np.uint8)
        arr[hi_mask, 1] = np.minimum(255, arr[hi_mask, 1].astype(np.int16) + 28).astype(np.uint8)
        arr[hi_mask, 2] = np.minimum(255, arr[hi_mask, 2].astype(np.int16) + 24).astype(np.uint8)
        canvas = Image.fromarray(arr, mode="RGBA")
    return canvas
