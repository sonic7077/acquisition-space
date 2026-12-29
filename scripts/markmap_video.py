"""Render a Markmap Explainer video (1920x1080@30fps) and fallback publishing covers."""
from __future__ import annotations

import argparse
from io import BytesIO
import json
from pathlib import Path
import subprocess

if __package__:
    from .lanshu_video import cover_font, lines_that_fit
    from .markmap_runtime import render_markmap
    from .pyav_media import extract_frame_rgb, ffmpeg_bin, load_font
    from .video_schemes import render_options
    from .video_validation import verify_render
else:
    from lanshu_video import cover_font, lines_that_fit
    from markmap_runtime import render_markmap
    from pyav_media import extract_frame_rgb, ffmpeg_bin, load_font
    from video_schemes import render_options
    from video_validation import verify_render


def render_covers(work: Path, title: str, duration: float) -> None:
    from PIL import Image, ImageDraw, ImageFont, ImageOps

    font_path = cover_font()
    at = max(0.3, min(duration - 0.5, duration * 0.45))
    ff = ffmpeg_bin()
    source = None
    if ff:
        try:
            frame = subprocess.run(
                [
                    ff, "-v", "error", "-nostdin", "-ss", f"{at:.2f}", "-i", str(work / "video.mp4"),
                    "-frames:v", "1", "-vf", "crop=iw:ih*0.86:0:0", "-c:v", "png", "-f", "image2pipe", "pipe:1",
                ],
                check=True, capture_output=True, timeout=35,
            )
            source = Image.open(BytesIO(frame.stdout)).convert("RGB")
        except (OSError, subprocess.SubprocessError):
            source = None
    if source is None:
        raw_img = extract_frame_rgb(work / "video.mp4", at_seconds=at)
        source = raw_img.crop((0, 0, raw_img.width, int(raw_img.height * 0.86)))

    clean_title = " ".join(str(title or "").split())[:72]
    for name, (width, height) in (("portrait", (900, 1200)), ("landscape", (1200, 900))):
        canvas = ImageOps.fit(source, (width, height), centering=(0.5, 0.45))
        sz = round(width * 0.068)
        text_face = ImageFont.truetype(str(font_path), sz) if font_path else load_font(sz, allow_download=True)
        margin = round(width * 0.07)
        rows = lines_that_fit(clean_title, text_face, width - 2 * margin)[:3]
        band_h = max(round(height * 0.24), len(rows) * round(sz * 1.32) + round(sz * 0.9))
        overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)
        odraw.rectangle((0, 0, width, band_h), fill=(24, 28, 40, 220))
        odraw.rectangle((0, band_h - 5, width, band_h), fill=(224, 65, 58, 255))
        canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")
        draw = ImageDraw.Draw(canvas)
        y = round((band_h - len(rows) * sz * 1.28) / 2)
        for line in rows:
            draw.text((margin, y), line, font=text_face, fill=(255, 255, 255))
            y += round(sz * 1.28)
        canvas.save(work / f"cover-{name}.png", format="PNG")


def render(manifest_path: Path) -> dict:
    work = manifest_path.parent.resolve()
    spec = json.loads(manifest_path.read_text(encoding="utf-8"))
    meta = render_markmap(manifest_path)
    duration = float(meta["duration"])
    if not spec.get("external_covers"):
        options = render_options(spec.get("prompt", ""))
        title = options.get("cover") or spec.get("cover") or spec.get("generic_title") or spec.get("title") or ""
        render_covers(work, title, duration)
    print("PROGRESS 97", flush=True)
    verify_render(work, "markmap", duration, covers=not spec.get("external_covers"), aspect_ratio="16:9")
    print("PROGRESS 100", flush=True)
    return meta


def main() -> None:
    parser = argparse.ArgumentParser(description="Render Markmap explainer video and covers.")
    parser.add_argument("--manifest", required=True, type=Path)
    args = parser.parse_args()
    render(args.manifest)


if __name__ == "__main__":
    main()
