"""Cloud-side Stage Bundlers & Execution Plan builders for browser timeline video engines.

Unifies `flat` (平涂矢量), `markmap` (思维导图), and `lanshu` (HyperFrames 10-style 信息图) into
compact, font-free `timeline-bundle.tar.gz` + `mix.m4a` payloads rendered on the thick client's
pure-Python Chrome CDP `render.timeline_video` atomic engine.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from typing import Any
import wave

from .packs import (
    STANDARD_PACK_SPECS,
    build_markmap_timeline_browser_js,
    ensure_pack_artifact,
    installed_pack_satisfies,
    load_pack_catalog,
)
from .skills import audit_execution_plan

LOG = logging.getLogger("acquisition.local_workshop.timeline_bundler")

SUPPORTED_TIMELINE_SCHEMES = frozenset({"flat", "markmap", "lanshu", "pixel"})


def client_supports_preprocess(node_info: dict[str, Any] | None, capability: str) -> bool:
    """Return True if the target thick client advertises the given client-side preprocessing capability."""
    if not isinstance(node_info, dict):
        return False
    caps = node_info.get("timeline_client_preprocess")
    if isinstance(caps, (list, tuple, set)):
        return str(capability) in {str(c) for c in caps}
    return False


def _encode_raw_narration_m4a(src_wav: Path, dest_m4a: Path, ffmpeg_bin: str) -> Path:
    """Fast single-pass mono AAC encode of raw narration WAV for client-side SFX synthesis & mixing."""
    tmp = dest_m4a.with_suffix(".m4a.tmp")
    subprocess.run(
        [
            ffmpeg_bin, "-y", "-v", "error", "-nostdin",
            "-i", str(src_wav),
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "1",
            "-movflags", "+faststart",
            "-f", "ipod",
            str(tmp),
        ],
        check=True,
        timeout=120,
    )
    tmp.replace(dest_m4a)
    return dest_m4a


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(256 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _pack_directory_to_tar_gz(src_dir: Path, dest_archive: Path) -> Path:
    """Pack `src_dir` into a symlink-free deterministic `.tar.gz`."""
    src_real = src_dir.resolve()
    tmp = dest_archive.with_suffix(".tar.gz.tmp")
    dest_archive.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tmp, "w:gz") as tar:
        for path in sorted(src_real.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(src_real).as_posix()
            info = tarfile.TarInfo(name=rel)
            info.size = path.stat().st_size
            info.mode = 0o644
            with path.open("rb") as fh:
                tar.addfile(info, fh)
    tmp.replace(dest_archive)
    return dest_archive


def _encode_wav_to_m4a(src_wav: Path, dest_m4a: Path, ffmpeg_bin: str) -> Path:
    """Transcode mixed 48kHz stereo WAV to compact AAC 192k M4A (~1.4 MB/min) for fast client transfer."""
    tmp = dest_m4a.with_suffix(".m4a.tmp")
    subprocess.run(
        [
            ffmpeg_bin, "-y", "-v", "error",
            "-i", str(src_wav),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart",
            "-f", "ipod",
            str(tmp),
        ],
        check=True,
        timeout=180,
    )
    tmp.replace(dest_m4a)
    return dest_m4a


def _resolve_client_narration_audio(work: Path, voice_wav: Path, ffmpeg_bin: str | None = None) -> Path:
    """B4: Pass native Minimax `narration.mp3` directly to thick client (0 server FFmpeg calls);
    fall back to compact M4A transcode only when MP3 is unavailable."""
    raw_mp3 = work / "narration.mp3"
    if raw_mp3.is_file() and raw_mp3.stat().st_size > 256:
        return raw_mp3
    ff = ffmpeg_bin or _resolve_ffmpeg_bin()
    return _encode_raw_narration_m4a(voice_wav, work / "narration.m4a", ff)


def _build_client_browser_markmap_html(outline_md: str, *, title: str = "") -> str:
    """B4: Pure-Python HTML shell rendered natively in client Chrome via `pack-web-render@1.3.0` (0 server Node.js)."""
    from html import escape

    safe_title = escape(str(title or "思维导图").strip()[:60])
    safe_md = json.dumps(str(outline_md or ""), ensure_ascii=False).replace("</script", "<\\/script")
    return (
        "<!doctype html>\n"
        '<html lang="zh-CN" data-client-markdown-render="1"><head><meta charset="utf-8"/>'
        f"<title>{safe_title}</title>"
        "<style>html,body{margin:0;padding:0;width:100%;height:100%;background:#ffffff;overflow:hidden;}"
        "#mindmap{width:100%;height:100%;display:block;}</style></head>\n"
        '<body><svg id="mindmap"></svg>\n'
        f'<script id="mm-outline-md" type="application/json">{safe_md}</script>\n'
        "<script>\n"
        "window.__MM_OUTLINE_MD__ = JSON.parse(document.getElementById('mm-outline-md').textContent);\n"
        "window.__bootClientMarkmap = function(){\n"
        "  if (typeof window.__renderMarkmapFromMarkdown === 'function') {\n"
        "    window.__renderMarkmapFromMarkdown(document.getElementById('mindmap'), window.__MM_OUTLINE_MD__);\n"
        "  }\n"
        "};\n"
        "</script>\n"
        "</body></html>\n"
    )


def _resolve_ffmpeg_bin() -> str:
    from scripts.lanshu_runtime import find_tool

    found = find_tool("ffmpeg")
    if found:
        return str(found)
    sys_ff = shutil.which("ffmpeg")
    if sys_ff:
        return sys_ff
    try:
        import imageio_ffmpeg

        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass
    raise RuntimeError("云端缺少 FFmpeg，无法生成端侧渲染音频包")


def _mix_rgb(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> str:
    k = max(0.0, min(1.0, float(t)))
    r = round(a[0] + (b[0] - a[0]) * k)
    g = round(a[1] + (b[1] - a[1]) * k)
    bl = round(a[2] + (b[2] - a[2]) * k)
    return f"#{r:02x}{g:02x}{bl:02x}"


def _build_brand_theme_palette(primary_hex: str | None, surface_mode: str = "light") -> dict[str, Any] | None:
    """Derive a cohesive high-contrast video stage palette from a 6-digit #RRGGBB brand primary color."""
    raw = str(primary_hex or "").strip()
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", raw):
        return None
    pr = int(raw[1:3], 16)
    pg = int(raw[3:5], 16)
    pb = int(raw[5:7], 16)
    rgb = (pr, pg, pb)
    dark = str(surface_mode or "light").strip().lower() == "dark"
    if dark:
        return {
            "primary": raw.upper(),
            "primaryDark": _mix_rgb(rgb, (10, 10, 14), 0.55),
            "accentLight": _mix_rgb(rgb, (255, 224, 150), 0.55),
            "bgTop": _mix_rgb(rgb, (14, 14, 20), 0.84),
            "bgMid": _mix_rgb(rgb, (22, 18, 26), 0.74),
            "bgBot": _mix_rgb(rgb, (10, 10, 16), 0.88),
            "gridLine": _mix_rgb(rgb, (255, 255, 255), 0.25),
            "deskTop": _mix_rgb(rgb, (12, 12, 18), 0.72),
            "deskBot": _mix_rgb(rgb, (8, 8, 12), 0.86),
            "ink": "#fff8f6",
            "dark": True,
            "tintRgba": f"rgba({pr},{pg},{pb},0.16)",
        }
    return {
        "primary": raw.upper(),
        "primaryDark": _mix_rgb(rgb, (24, 16, 18), 0.36),
        "accentLight": _mix_rgb(rgb, (255, 220, 140), 0.48),
        "bgTop": _mix_rgb(rgb, (255, 252, 250), 0.92),
        "bgMid": _mix_rgb(rgb, (252, 244, 240), 0.82),
        "bgBot": _mix_rgb(rgb, (244, 232, 226), 0.72),
        "gridLine": _mix_rgb(rgb, (248, 240, 236), 0.65),
        "deskTop": _mix_rgb(rgb, (242, 226, 220), 0.42),
        "deskBot": _mix_rgb(rgb, (180, 150, 142), 0.30),
        "ink": _mix_rgb(rgb, (22, 18, 24), 0.74),
        "dark": False,
        "tintRgba": f"rgba({pr},{pg},{pb},0.12)",
    }


def _font_import_css(font_keys: list[str] | tuple[str, ...]) -> str:
    seen: list[str] = []
    for k in font_keys:
        clean = str(k or "").strip()
        if clean and clean not in seen:
            seen.append(clean)
    return "\n".join(f'@import url("/__fonts__/{k}/index.css");' for k in seen) + "\n"


def prepare_flat_bundle(work: Path, spec: dict[str, Any], *, client_preprocess: bool = False) -> dict[str, Any]:
    """Stage compact Flat Vector bundle (plan + stagekit + engine, zero fonts/BGM).

    When `client_preprocess=True`, cloud skips SFX synthesis and 3-track FFmpeg mixing, shipping
    raw `narration.m4a` + `audio_spec.json` so the thick client runs SFX + BGM ducking locally.
    """
    from scripts.flat_runtime import (
        ENGINE_DIR,
        STAGEKIT_DIR,
        _build_badge,
        _mix_flat_audio,
        _render_flat_sfx,
        require_flat_plan,
        sanitize_flat_plan,
    )
    from scripts.video_schemes import render_options

    work = Path(work).resolve()
    voice_wav = work / "narration.wav"
    if not voice_wav.is_file():
        raise RuntimeError("缺少 narration.wav 配音文件")
    with wave.open(str(voice_wav), "rb") as wf:
        duration = wf.getnframes() / float(wf.getframerate())

    captions = json.loads((work / "captions.json").read_text(encoding="utf-8"))
    title = str(spec.get("generic_title") or spec.get("title") or "平涂矢量拆解").strip()
    body = str(spec.get("body") or "").strip()
    owner_persona = spec.get("owner_persona") if isinstance(spec.get("owner_persona"), dict) else None
    options = render_options(spec.get("prompt", ""))
    enable_bgm = bool(options.get("music", True))

    canvas_scene_file = work / "flat_canvas_scene.js"
    blueprint_file = work / "flat_blueprint.json"
    use_canvas_mode = False
    scene_code = ""
    blueprint: dict[str, Any] = {}
    if canvas_scene_file.is_file():
        from scripts.flat_canvas_sandbox import strip_js_fence, validate_flat_canvas_js

        scene_code = strip_js_fence(canvas_scene_file.read_text(encoding="utf-8"))
        ok_canvas, canvas_reason = validate_flat_canvas_js(scene_code, check_node_syntax=True)
        if not ok_canvas:
            raise RuntimeError(f"平涂精修画布脚本校验失败：{canvas_reason}")
        if blueprint_file.is_file():
            try:
                loaded_bp = json.loads(blueprint_file.read_text(encoding="utf-8"))
                if isinstance(loaded_bp, dict):
                    blueprint = loaded_bp
            except (OSError, ValueError):
                blueprint = {}
        use_canvas_mode = True
        plan = {
            "source": "ai_flat_canvas_refined",
            "shots": blueprint.get("cuts") or [],
            "actions": blueprint.get("actions") or [],
        }
    else:
        raw_plan = None
        plan_file = work / "flat_plan.json"
        if plan_file.is_file():
            try:
                raw_plan = json.loads(plan_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw_plan = None
        plan = require_flat_plan(raw_plan, duration) if spec.get("strict_ai_director") else sanitize_flat_plan(
            raw_plan,
            title=title,
            body=body,
            captions=captions,
            duration=duration,
            owner_persona=owner_persona,
        )

    ffmpeg_bin = _resolve_ffmpeg_bin()
    sfx_wav: Path | None = None
    if client_preprocess:
        audio_m4a = _resolve_client_narration_audio(work, voice_wav, ffmpeg_bin)
        sfx_enabled_meta = bool(plan.get("actions"))
    else:
        sfx_wav = _render_flat_sfx(work, plan.get("actions") or [], duration)
        mix_wav = work / "_client_mix.wav"
        _mix_flat_audio(work, voice_wav, sfx_wav, duration, mix_wav, ffmpeg_bin, enable_bgm=enable_bgm)
        audio_m4a = _encode_wav_to_m4a(mix_wav, work / "mix.m4a", ffmpeg_bin)
        mix_wav.unlink(missing_ok=True)
        sfx_enabled_meta = bool(sfx_wav and sfx_wav.is_file())

    stage = work / "_client_flat_stage"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True, exist_ok=True)
    brand_palette = _build_brand_theme_palette(
        spec.get("brand_primary_color"),
        str(spec.get("brand_surface_mode") or "light"),
    )
    if brand_palette:
        plan = {**plan, "brand_palette": brand_palette}
    try:
        eng_dest = stage / "engine"
        eng_dest.mkdir(parents=True, exist_ok=True)
        if use_canvas_mode:
            shutil.copyfile(ENGINE_DIR / "flat_canvas_host.js", eng_dest / "flat_canvas_host.js")
            shutil.copyfile(ENGINE_DIR / "flat_canvas_host.html", stage / "index.html")
            (stage / "scene.js").write_text(scene_code, encoding="utf-8")
            canvas_cfg = {
                "duration": round(duration, 3),
                "title": str(blueprint.get("title") or title)[:40],
                "subtitles": captions,
                "chapters": blueprint.get("chapters") or [],
                "cuts": blueprint.get("cuts") or [],
                "persona": _build_badge(owner_persona),
                **({"brand_palette": brand_palette} if brand_palette else {}),
            }
            (stage / "canvas_config.json").write_text(json.dumps(canvas_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            shutil.copytree(STAGEKIT_DIR, stage / "stagekit")
            for fname in ("flat_player.js", "flat_stages.js"):
                src = ENGINE_DIR / fname
                if src.is_file():
                    shutil.copyfile(src, eng_dest / fname)
            shutil.copyfile(ENGINE_DIR / "index.html", stage / "index.html")
            (stage / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
        (stage / "fonts.css").write_text(_font_import_css(["sans"]), encoding="utf-8")
        if client_preprocess:
            audio_spec = {
                "engine": "flat",
                "duration_sec": round(duration, 3),
                "enable_bgm": enable_bgm,
                "actions": plan.get("actions") or [],
            }
            (stage / "audio_spec.json").write_text(json.dumps(audio_spec, ensure_ascii=False, indent=2), encoding="utf-8")
        bundle_meta = {
            "engine": "flat",
            "entry_html": "index.html",
            "duration_sec": round(duration, 3),
            "fps": 30,
            "width": 1920,
            "height": 1080,
            "storyboard_source": plan.get("source", "rule_flat_plan"),
            "shots": len(plan.get("shots") or []),
            "sfx_enabled": sfx_enabled_meta,
            "bgm_enabled": enable_bgm,
            "client_preprocess": bool(client_preprocess),
            "font_keys": ["sans"],
        }
        (stage / "bundle_meta.json").write_text(json.dumps(bundle_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        archive = _pack_directory_to_tar_gz(stage, work / "timeline-bundle.tar.gz")
    finally:
        shutil.rmtree(stage, ignore_errors=True)

    cover_title = options.get("cover") or spec.get("title") or spec.get("generic_title") or spec.get("cover") or ""
    return {
        "engine": "flat",
        "entry_html": "index.html",
        "bundle_archive": archive,
        "audio_file": audio_m4a,
        "duration_sec": round(duration, 3),
        "cover_title": cover_title,
        "cover_at_sec": None,
        "client_preprocess": bool(client_preprocess),
        "render_meta": {
            "lanshu_engine": "client_flat_canvas_2d" if use_canvas_mode else "client_flat_stagekit",
            "storyboard_source": plan.get("source", "rule_flat_plan"),
            "resolution": "1920x1080",
            "aspect_ratio": "16:9",
            "fps": 30,
            "shots": len(plan.get("shots") or []),
            "sfx_enabled": sfx_enabled_meta,
            "bgm_enabled": enable_bgm,
            "client_preprocess": bool(client_preprocess),
            "duration": round(duration, 3),
        },
    }


def _resolve_markmap_cli_only() -> tuple[Path, list[str], Path] | None:
    """Resolve Markmap CLI + Node without requiring a cloud Chromium binary (for client_preprocess mode)."""
    from scripts.lanshu_runtime import find_node_cli
    from scripts.markmap_runtime import _find_markmap_bin, runtime_root, runtime_settings

    full = runtime_settings()
    if full:
        return full[0], full[1], full[3]
    root = runtime_root()
    node_cli = find_node_cli()
    mm_bin = _find_markmap_bin(root)
    if root.is_dir() and node_cli and mm_bin and mm_bin.is_file():
        return root, node_cli, mm_bin
    return None


def prepare_markmap_bundle(work: Path, spec: dict[str, Any], *, client_preprocess: bool = False) -> dict[str, Any]:
    """Build Markmap bundle for thick-client rendering.

    When `client_preprocess=True`, cloud ONLY runs fast pure-JS `@markmap/cli` (~0.3s, zero browser!),
    shipping `mindmap.html` + `outline.md` + `markmap_preprocess.json` + raw `narration.m4a` so the
    thick client executes DOM measure, storyboard, Chrome V8 timeline build, player assembly & mix locally.
    """
    from scripts.lanshu_runtime import find_tool, safe_environment
    from scripts.markmap_runtime import (
        MARKMAP_CLI_VERSION,
        SOURCES,
        _build_local_font_css,
        build_default_outline,
        build_markmap_timeline_with_zero_warnings,
        build_storyboard_from_layout,
        captions_to_timing,
        runtime_ready,
        runtime_settings,
        sanitize_outline_md,
        write_srt_from_timing,
    )
    from scripts.video_schemes import render_options

    strict = bool(spec.get("strict_ai_director"))
    if strict:
        # Send the server-built player to older clients as well: no client-side rule planner.
        client_preprocess = False
        from ..pixel_media import _verified_markmap_plan
        if not _verified_markmap_plan(work) or not (work / "markmap_outline.md").is_file():
            raise RuntimeError("缺少通过校验的导图分镜或大纲")

        qa = json.loads((work / "markmap_qa_report.json").read_text(encoding="utf-8"))
        qa["preview_frame_count"] = len(qa.pop("preview_frames"))
    work = Path(work).resolve()
    narration_wav = work / "narration.wav"
    if not narration_wav.is_file():
        raise RuntimeError("缺少配音文件 narration.wav")
    captions_path = work / "captions.json"
    captions = json.loads(captions_path.read_text(encoding="utf-8")) if captions_path.is_file() else []

    options = render_options(spec.get("prompt", ""))
    cover_title = options.get("cover") or spec.get("title") or spec.get("generic_title") or spec.get("cover") or ""

    if client_preprocess:
        cli_tuple = _resolve_markmap_cli_only()
        proj = work / "_client_markmap_light"
        shutil.rmtree(proj, ignore_errors=True)
        video_dir = proj / "video"
        dist_dir = proj / "dist"
        audio_dir = proj / "assets" / "audio"
        for d in (video_dir, dist_dir, audio_dir):
            d.mkdir(parents=True, exist_ok=True)
        try:
            timing = captions_to_timing(captions, narration_wav, video_dir, audio_dir, work_dir=work)
            outline_file = work / "markmap_outline.md"
            if outline_file.is_file() and outline_file.read_text(encoding="utf-8").strip():
                outline_md = sanitize_outline_md(outline_file.read_text(encoding="utf-8"), fallback_title=spec.get("title") or "")
                outline_source = "ai_markmap_outline"
            else:
                outline_md = build_default_outline(spec.get("title") or "", spec.get("body") or "", captions)
                outline_source = "rule_markmap_outline"
            (proj / "outline.md").write_text(outline_md, encoding="utf-8")

            use_browser_markmap = bool(spec.get("prefer_browser_markmap")) or (cli_tuple is None)
            if use_browser_markmap:
                (dist_dir / "mindmap.html").write_text(
                    _build_client_browser_markmap_html(outline_md, title=str(spec.get("title") or "")),
                    encoding="utf-8",
                )
            else:
                rt_root, node_cli, markmap_bin = cli_tuple
                env = safe_environment()
                markmap_cmd = [*node_cli, str(markmap_bin), str(proj / "outline.md"), "-o", str(dist_dir / "mindmap.html"), "--no-open"]
                mm_res = subprocess.run(markmap_cmd, cwd=proj, env=env, capture_output=True, text=True, timeout=90)
                if mm_res.returncode != 0 or not (dist_dir / "mindmap.html").is_file():
                    if not strict and outline_source == "ai_markmap_outline":
                        outline_md = build_default_outline(spec.get("title") or "", spec.get("body") or "", captions)
                        outline_source = "rule_markmap_outline_fallback"
                        (proj / "outline.md").write_text(outline_md, encoding="utf-8")
                        mm_res = subprocess.run(markmap_cmd, cwd=proj, env=env, capture_output=True, text=True, timeout=90)
                    if mm_res.returncode != 0 or not (dist_dir / "mindmap.html").is_file():
                        (dist_dir / "mindmap.html").write_text(
                            _build_client_browser_markmap_html(outline_md, title=str(spec.get("title") or "")),
                            encoding="utf-8",
                        )
            # Persist interactive mindmap.html & outline.md into work dir for user deliverables!
            shutil.copy2(dist_dir / "mindmap.html", work / "mindmap.html")
            (work / "markmap_outline.md").write_text(outline_md, encoding="utf-8")
            if not (work / "narration.srt").is_file():
                write_srt_from_timing(timing, work / "narration.srt")

            ai_plan = None
            ai_plan_path = work / "markmap_storyboard_plan.json"
            if ai_plan_path.is_file():
                try:
                    parsed = json.loads(ai_plan_path.read_text(encoding="utf-8"))
                    if isinstance(parsed, dict):
                        ai_plan = parsed
                except (OSError, ValueError):
                    ai_plan = None

            ffmpeg_path = find_tool("ffmpeg") or _resolve_ffmpeg_bin()
            audio_m4a = _resolve_client_narration_audio(work, narration_wav, str(ffmpeg_path))
            est_duration = round(float(timing.get("total") or 6.0) + 0.85, 3)

            stage = work / "_client_markmap_stage"
            shutil.rmtree(stage, ignore_errors=True)
            stage.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copyfile(dist_dir / "mindmap.html", stage / "mindmap.html")
                (stage / "outline.md").write_text(outline_md, encoding="utf-8")
                (stage / "fonts.css").write_text(_font_import_css(["sans", "long-cang", "xiaowei"]), encoding="utf-8")
                (stage / "build_timeline_browser.js").write_text(build_markmap_timeline_browser_js(), encoding="utf-8")
                shutil.copyfile(SOURCES / "scripts" / "player_core.js", stage / "player_core.js")
                preprocess_payload = {
                    "engine": "markmap",
                    "timing": timing,
                    "ai_plan": ai_plan,
                    "owner_persona": spec.get("owner_persona") if isinstance(spec.get("owner_persona"), dict) else None,
                    "markmap_style": str(spec.get("markmap_style") or "clean"),
                    "markmap_badge_enabled": bool(spec.get("markmap_badge_enabled", False)),
                    "large_captions": bool(options.get("large_captions", False)),
                    "prompt": str(spec.get("prompt") or ""),
                    "outline_source": outline_source,
                }
                (stage / "markmap_preprocess.json").write_text(
                    json.dumps(preprocess_payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                bundle_meta = {
                    "engine": "markmap",
                    "entry_html": "player.html",
                    "duration_sec": est_duration,
                    "fps": 30,
                    "width": 1920,
                    "height": 1080,
                    "client_preprocess": True,
                    "font_keys": ["sans", "long-cang", "xiaowei"],
                }
                (stage / "bundle_meta.json").write_text(json.dumps(bundle_meta, ensure_ascii=False, indent=2), encoding="utf-8")
                archive = _pack_directory_to_tar_gz(stage, work / "timeline-bundle.tar.gz")
            finally:
                shutil.rmtree(stage, ignore_errors=True)
        finally:
            shutil.rmtree(proj, ignore_errors=True)

        return {
            "engine": "markmap",
            "entry_html": "player.html",
            "bundle_archive": archive,
            "audio_file": audio_m4a,
            "duration_sec": est_duration,
            "cover_title": cover_title,
            "cover_at_sec": None,
            "client_preprocess": True,
            "render_meta": {
                "lanshu_engine": "client_markmap",
                "markmap_cli": MARKMAP_CLI_VERSION,
                "storyboard_source": outline_source,
                "resolution": "1920x1080",
                "aspect_ratio": "16:9",
                "fps": 30,
                "client_preprocess": True,
                "duration": est_duration,
            },
        }

    settings = runtime_settings()
    if not settings or not runtime_ready():
        raise RuntimeError("云端 Markmap 前置环境未就绪")
    rt_root, node_cli, browser_path, markmap_bin = settings

    proj = work / "_client_markmap_proj"
    shutil.rmtree(proj, ignore_errors=True)
    tools_dir = proj / "tools"
    video_dir = proj / "video"
    dist_dir = proj / "dist"
    audio_dir = proj / "assets" / "audio"
    for d in (tools_dir, video_dir, dist_dir, audio_dir):
        d.mkdir(parents=True, exist_ok=True)

    try:
        for src_file in (SOURCES / "scripts").iterdir():
            if src_file.is_file():
                shutil.copy2(src_file, tools_dir / src_file.name)
        shutil.copy2(SOURCES / "scripts" / "player_core.js", video_dir / "player_core.js")
        nm_link = tools_dir / "node_modules"
        if nm_link.exists() or nm_link.is_symlink():
            nm_link.unlink()
        os.symlink(rt_root / "node_modules", nm_link)

        timing = captions_to_timing(captions, narration_wav, video_dir, audio_dir, work_dir=work)
        # Cloud measure.mjs uses local font files for exact glyph bounding box measurement
        cloud_font_css = _build_local_font_css()
        if cloud_font_css:
            (video_dir / "fonts.css").write_text(cloud_font_css, encoding="utf-8")

        outline_file = work / "markmap_outline.md"
        if outline_file.is_file() and outline_file.read_text(encoding="utf-8").strip():
            outline_md = sanitize_outline_md(outline_file.read_text(encoding="utf-8"), fallback_title=spec.get("title") or "")
            outline_source = "ai_markmap_outline"
        else:
            if strict:
                raise RuntimeError("缺少思维导图大纲")
            outline_md = build_default_outline(spec.get("title") or "", spec.get("body") or "", captions)
            outline_source = "rule_markmap_outline"
        (proj / "outline.md").write_text(outline_md, encoding="utf-8")

        ffmpeg_path = find_tool("ffmpeg") or _resolve_ffmpeg_bin()
        ffprobe_path = find_tool("ffprobe") or shutil.which("ffprobe") or ""
        env = {
            **safe_environment(),
            "MARKMAP_BROWSER_PATH": str(browser_path),
            "MARKMAP_FFMPEG_PATH": str(ffmpeg_path),
            "MARKMAP_FFPROBE_PATH": str(ffprobe_path),
        }

        markmap_cmd = [*node_cli, str(markmap_bin), str(proj / "outline.md"), "-o", str(dist_dir / "mindmap.html"), "--no-open"]
        mm_res = subprocess.run(markmap_cmd, cwd=tools_dir, env=env, capture_output=True, text=True, timeout=90)
        if mm_res.returncode != 0 or not (dist_dir / "mindmap.html").is_file():
            raise RuntimeError(f"Markmap HTML 生成失败：{(mm_res.stderr or mm_res.stdout).strip()[-300:]}")

        meas_res = subprocess.run([*node_cli, "measure.mjs"], cwd=tools_dir, env=env, capture_output=True, text=True, timeout=90)
        if meas_res.returncode != 0 or not (video_dir / "layout.json").is_file():
            if not strict and outline_source == "ai_markmap_outline":
                outline_md = build_default_outline(spec.get("title") or "", spec.get("body") or "", captions)
                outline_source = "rule_markmap_outline_fallback"
                (proj / "outline.md").write_text(outline_md, encoding="utf-8")
                subprocess.run(markmap_cmd, cwd=tools_dir, env=env, check=True, capture_output=True, text=True, timeout=90)
                meas_res = subprocess.run([*node_cli, "measure.mjs"], cwd=tools_dir, env=env, capture_output=True, text=True, timeout=90)
            if meas_res.returncode != 0 or not (video_dir / "layout.json").is_file():
                raise RuntimeError(f"Markmap 节点测量失败：{(meas_res.stderr or meas_res.stdout).strip()[-300:]}")

        layout = json.loads((video_dir / "layout.json").read_text(encoding="utf-8"))
        ai_plan = None
        ai_plan_path = work / "markmap_storyboard_plan.json"
        if ai_plan_path.is_file():
            try:
                parsed = json.loads(ai_plan_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    ai_plan = parsed
            except (OSError, ValueError):
                ai_plan = None
        mm_style = str(spec.get("markmap_style") or "clean")
        mm_badge_enabled = spec.get("markmap_badge_enabled")
        storyboard = build_storyboard_from_layout(
            layout,
            timing,
            ai_plan=ai_plan,
            allow_rule_fallback=not strict,
            owner_persona=spec.get("owner_persona"),
            prompt=spec.get("prompt") or "",
            markmap_style=mm_style,
            badge_enabled=(bool(mm_badge_enabled) if mm_badge_enabled is not None else None),
        )
        storyboard, timeline, _warn_cnt, _ = build_markmap_timeline_with_zero_warnings(
            storyboard, video_dir, tools_dir, node_cli, env,
        )
        video_duration = float(timeline["meta"]["videoDuration"])
        # Persist deliverables before cleanup
        if (dist_dir / "mindmap.html").is_file():
            shutil.copy2(dist_dir / "mindmap.html", work / "mindmap.html")
        (work / "markmap_outline.md").write_text(outline_md, encoding="utf-8")
        try:
            ov_res = subprocess.run([*node_cli, "shot_overview.mjs"], cwd=tools_dir, env=env, capture_output=True, text=True, timeout=60)
            if ov_res.returncode == 0 and (dist_dir / "导图全览.png").is_file():
                shutil.copy2(dist_dir / "导图全览.png", work / "mindmap-overview.png")
        except Exception:
            pass

        # Rewrite fonts.css to point at client's `/__fonts__/` HTTP mount before building self-contained player.html
        client_font_css = _font_import_css(["sans", "long-cang", "xiaowei"])
        (video_dir / "fonts.css").write_text(client_font_css, encoding="utf-8")

        bp_res = subprocess.run([*node_cli, "build_player.mjs"], cwd=tools_dir, env=env, capture_output=True, text=True, timeout=60)
        if bp_res.returncode != 0 or not (video_dir / "player.html").is_file():
            raise RuntimeError(f"Markmap 播放器构建失败：{(bp_res.stderr or bp_res.stdout).strip()[-300:]}")

        mix_res = subprocess.run([sys.executable, "make_mix.py"], cwd=tools_dir, env=env, capture_output=True, text=True, timeout=120)
        if mix_res.returncode != 0 or not (audio_dir / "mix.wav").is_file():
            raise RuntimeError(f"Markmap 混音失败：{(mix_res.stderr or mix_res.stdout).strip()[-300:]}")
        audio_m4a = _encode_wav_to_m4a(audio_dir / "mix.wav", work / "mix.m4a", str(ffmpeg_path))

        stage = work / "_client_markmap_stage"
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True, exist_ok=True)
        try:
            player_html = (video_dir / "player.html").read_text(encoding="utf-8")
            mm_bp = _build_brand_theme_palette(
                spec.get("brand_primary_color"),
                str(spec.get("brand_surface_mode") or "light"),
            )
            if mm_bp:
                mm_style = (
                    '<style id="acq-brand-theme">'
                    f':root {{ --acq-brand-primary: {mm_bp["primary"]}; --acq-brand-bg: {mm_bp["bgTop"]}; }}'
                    f'html, body {{ background: linear-gradient(180deg, {mm_bp["bgTop"]}, {mm_bp["bgMid"]}) !important; }}'
                    f'body::after {{ content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 90;'
                    f' background: radial-gradient(circle at 50% 45%, transparent 45%, {mm_bp["tintRgba"]} 100%); }}'
                    f'.markmap-link, path.markmap-link {{ stroke: {mm_bp["primary"]} !important; }}'
                    f'circle {{ stroke: {mm_bp["primary"]} !important; }}'
                    '</style>'
                )
                player_html = player_html.replace("</head>", mm_style + "\n</head>", 1) if "</head>" in player_html else (mm_style + player_html)
            (stage / "player.html").write_text(player_html, encoding="utf-8")
            bundle_meta = {
                "engine": "markmap",
                "entry_html": "player.html",
                "duration_sec": round(video_duration, 3),
                "fps": 30,
                "width": 1920,
                "height": 1080,
                "nodes": len(layout.get("nodes") or []),
                "shots": len(timeline.get("shots") or []),
                "strokes": len(timeline.get("strokes") or []),
                "client_preprocess": False,
                "font_keys": ["sans", "long-cang", "xiaowei"],
            }
            (stage / "bundle_meta.json").write_text(json.dumps(bundle_meta, ensure_ascii=False, indent=2), encoding="utf-8")
            archive = _pack_directory_to_tar_gz(stage, work / "timeline-bundle.tar.gz")
        finally:
            shutil.rmtree(stage, ignore_errors=True)
    finally:
        shutil.rmtree(proj, ignore_errors=True)

    return {
        "engine": "markmap",
        "entry_html": "player.html",
        "bundle_archive": archive,
        "audio_file": audio_m4a,
        "duration_sec": round(video_duration, 3),
        "cover_title": cover_title,
        "cover_at_sec": None,
        "client_preprocess": False,
        "render_meta": {
            "lanshu_engine": "client_markmap",
            "markmap_cli": MARKMAP_CLI_VERSION,
            "storyboard_source": "ai_markmap_storyboard" if strict else outline_source,
            **({"qa": {**qa, "timing_source": timing.get("timing_source"),
                       "alignment_warning": timing.get("alignment_warning")}} if strict else {}),
            "resolution": "1920x1080",
            "aspect_ratio": "16:9",
            "fps": 30,
            "nodes": len(layout.get("nodes") or []),
            "shots": len(timeline.get("shots") or []),
            "strokes": len(timeline.get("strokes") or []),
            "client_preprocess": False,
            "duration": round(video_duration, 3),
        },
    }


def prepare_lanshu_bundle(work: Path, spec: dict[str, Any], *, client_preprocess: bool = False) -> dict[str, Any]:
    """Prepare lightweight Lanshu (HyperFrames 10-style) web bundle (zero heavy fonts).

    When `client_preprocess=True`, cloud skips Whisper alignment, procedural `sound_bed()` synthesis,
    and FFmpeg `amix`, shipping baseline `lib/story.js` + `lanshu_preprocess.json` + raw `narration.m4a`
    so the thick client runs high-precision word alignment & sound-bed mixing locally.
    """
    from scripts.lanshu_runtime import (
        SOURCES,
        STYLE_FONTS,
        UPSTREAM_STYLES,
        _run_hf_check_detailed,
        local_html,
        make_story,
        offline_lanshu_words,
        runtime_settings,
        safe_environment,
        sound_bed,
    )
    from scripts.video_schemes import render_options
    from scripts.video_story import prepare_storyboard

    work = Path(work).resolve()
    style = str(spec.get("variant") or "editorial")
    if style not in UPSTREAM_STYLES:
        style = "editorial"
    kit = UPSTREAM_STYLES[style]
    options = render_options(spec.get("prompt", ""))

    storyboard_path = work / "storyboard.json"
    if storyboard_path.is_file() and not spec.get("strict_ai_director"):
        storyboard = json.loads(storyboard_path.read_text(encoding="utf-8"))
    else:
        storyboard = prepare_storyboard(work, spec)

    narration = work / "narration.wav"
    if not narration.is_file():
        raise RuntimeError("缺少 narration.wav 配音文件")
    with wave.open(str(narration), "rb") as audio_wf:
        narr_duration = audio_wf.getnframes() / float(audio_wf.getframerate())

    captions = json.loads((work / "captions.json").read_text(encoding="utf-8"))
    title = str(spec.get("title") or "").strip()[:48]
    persona = spec.get("owner_persona") or (storyboard.get("persona") if isinstance(storyboard, dict) else None)
    aligned_words = None if client_preprocess else offline_lanshu_words(work, narration, narr_duration)
    story = make_story(
        title,
        captions,
        storyboard,
        narr_duration,
        options.get("emphasis", ""),
        aligned_words=aligned_words,
        persona=persona,
    )
    story_duration = float(story["duration"])

    # Locate gsap.min.js from managed lanshu runtime or fallback
    gsap_src: Path | None = None
    settings = runtime_settings()
    if settings is not None:
        cand = settings[0] / "node_modules" / "gsap" / "dist" / "gsap.min.js"
        if cand.is_file():
            gsap_src = cand
    if gsap_src is None:
        raise RuntimeError("云端缺少 Lanshu GSAP 运行资源，请先补齐视频运行环境")

    ffmpeg_bin = _resolve_ffmpeg_bin()
    if client_preprocess:
        audio_file = _resolve_client_narration_audio(work, narration, ffmpeg_bin)
    else:
        sfx_wav = work / "_client_lanshu_sfx.wav"
        sound_bed(sfx_wav, story, options, style=style)
        mix_m4a = work / "mix.m4a"
        tmp_m4a = mix_m4a.with_suffix(".m4a.tmp")
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-v", "error", "-xerror", "-nostdin",
                "-i", str(narration), "-i", str(sfx_wav),
                "-filter_complex",
                "[0:a]asetpts=PTS-STARTPTS,apad[voice];[1:a]asetpts=PTS-STARTPTS[bed];"
                "[voice][bed]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95:latency=1[audio]",
                "-map", "[audio]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-t", f"{story_duration:.3f}", "-movflags", "+faststart", "-f", "ipod", str(tmp_m4a),
            ],
            check=True,
            timeout=180,
        )
        tmp_m4a.replace(mix_m4a)
        sfx_wav.unlink(missing_ok=True)
        audio_file = mix_m4a

    # Stage lightweight bundle referencing client `/__fonts__/`
    font_keys = ["sans", "serif", *STYLE_FONTS.get(style, ())]
    font_css = _font_import_css(font_keys)

    stage = work / "_client_lanshu_stage"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True, exist_ok=True)
    try:
        (stage / "assets" / "vendor").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(gsap_src, stage / "assets" / "vendor" / "gsap.min.js")
        lib = stage / "lib"
        shutil.copytree(SOURCES / "kits" / kit, lib / "kit", ignore=shutil.ignore_patterns("index.html"))
        shutil.copyfile(SOURCES / "core.js", lib / "core.js")
        with (lib / "story.js").open("w", encoding="utf-8") as stream:
            for var_name, value in (
                ("STORY", story),
                ("ACQUISITION_BEATS", storyboard.get("beats", [])),
                ("ACQUISITION_OPTIONS", options),
                ("ACQUISITION_STYLE", kit),
                ("ACQUISITION_PERSONA", persona),
            ):
                stream.write(f"window.{var_name} = {json.dumps(value, allow_nan=False)};\n")

        custom_beats = work / "custom_beats.js"
        if spec.get("quality") == "refined" and not custom_beats.is_file():
            raise RuntimeError("蓝书精修缺少专属动效脚本")
        if custom_beats.is_file():
            shutil.copyfile(custom_beats, stage / "beats.js")
            beats_source = "ai_custom_beats"
        else:
            shutil.copyfile(SOURCES / "performed_beats.js", stage / "beats.js")
            beats_source = "performed_beats"

        extra_css = (
            '\n.kit-ghost > span { color: rgba(237, 235, 230, 0.56) !important; }'
            if style == "drafting" else ""
        )
        tone_opt = options.get("tone")
        tone_css = ""
        lanshu_bp = _build_brand_theme_palette(
            spec.get("brand_primary_color"),
            str(spec.get("brand_surface_mode") or "light"),
        )
        if lanshu_bp:
            bp_p = lanshu_bp["primary"]
            bp_bg_overlay = (
                f'background: radial-gradient(circle at 50% 45%, {lanshu_bp["tintRgba"]}, rgba(14,8,10,0.22));'
                if lanshu_bp["dark"]
                else f'background: radial-gradient(circle at 50% 45%, rgba(255,255,255,0.03), {lanshu_bp["tintRgba"]});'
            )
            tone_css = (
                f"\n:root {{ --kit-accent: {bp_p} !important; --accent: {bp_p} !important;"
                f" --primary: {bp_p} !important; --acquisition-tone: {bp_p} !important; }}"
                f'\n#root::after {{ content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 45; {bp_bg_overlay} }}'
                f"\n.kit-bar-fill, .kit-progress-fill, .kit-badge-accent {{ background-color: {bp_p} !important; }}"
                f"\n.kit-highlight, .kit-accent-text {{ color: {bp_p} !important; }}"
                f"\n.kit-card-accent {{ border-color: {bp_p} !important; }}"
            )
        elif tone_opt == "warm":
            tone_css = (
                "\n:root { --kit-accent: #c94c24; --acquisition-tone: #c94c24; }"
                '\n#root::after { content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 45;'
                " background: radial-gradient(circle at 50% 45%, rgba(255,176,92,0.06), rgba(196,78,34,0.12)); }"
            )
        elif tone_opt == "cool":
            tone_css = (
                "\n:root { --kit-accent: #1d86b8; --acquisition-tone: #1d86b8; }"
                '\n#root::after { content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 45;'
                " background: radial-gradient(circle at 50% 45%, rgba(72,188,242,0.06), rgba(20,96,148,0.13)); }"
            )
        (stage / "assets" / "acquisition.css").write_text(
            ":root { --acquisition-tone: " + {"warm": "#b25932", "cool": "#24769c"}.get(tone_opt, "currentColor") + "; }"
            "\n.acq-beat-art { pointer-events: none; position: absolute; -webkit-font-smoothing: antialiased;"
            " -moz-osx-font-smoothing: grayscale; text-rendering: geometricPrecision; font-synthesis: none; }"
            '\n.acq-step-title { font-family: "Noto Sans SC", sans-serif !important; font-weight: 600;'
            " letter-spacing: 0.02em; line-height: 1.3; font-synthesis: none; }"
            '\n.acq-step-text { font-family: "Noto Sans SC", sans-serif !important; font-weight: 500;'
            " letter-spacing: 0.02em; line-height: 1.4; font-synthesis: none; }"
            '\n.acq-persona-badge { font-family: "Noto Sans SC", sans-serif; font-synthesis: none;'
            " -webkit-font-smoothing: antialiased; text-rendering: geometricPrecision; pointer-events: none; }"
            "\n.acq-has-gold-namecard .kit-chap, .acq-has-gold-namecard .kit-recap-badge { left: auto !important; right: 44px !important; }"
            "\n.kit-cap > .acq-emphasis { font-weight: 700; text-decoration: underline; "
            "text-underline-offset: .15em; text-decoration-color: var(--kit-accent, #f19953); }"
            + tone_css + extra_css,
            encoding="utf-8",
        )
        raw_html = (SOURCES / "kits" / kit / "index.html").read_text(encoding="utf-8")
        rendered_html = local_html(raw_html, story_duration, narr_duration, style, font_css, options.get("large_captions", False))
        rendered_html = re.sub(r"<audio\b[^>]*>.*?</audio>", "", rendered_html, flags=re.S | re.I)
        (stage / "index.html").write_text(rendered_html, encoding="utf-8")

        if client_preprocess:
            lanshu_prep = {
                "engine": "lanshu",
                "style": style,
                "kit": kit,
                "duration_sec": round(story_duration, 3),
                "narr_duration_sec": round(narr_duration, 3),
                "enable_word_alignment": True,
                "options": options,
                "persona": persona,
                "beats": storyboard.get("beats", []),
                "story": story,
            }
            (stage / "lanshu_preprocess.json").write_text(
                json.dumps(lanshu_prep, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        if beats_source == "ai_custom_beats":
            if settings is None:
                raise RuntimeError("蓝书精修需要 HyperFrames 校验环境")
            hf_root, node_cli, browser = settings
            cli = [*node_cli, str(hf_root / "node_modules/hyperframes/bin/hyperframes.mjs")]
            hf_env = {**safe_environment(), "HYPERFRAMES_BROWSER_PATH": str(browser)}
            ok, _ = _run_hf_check_detailed(cli, stage, hf_env, allow_advisory_visual=False, style=style)
            if not ok:
                raise RuntimeError("蓝书精修动效未通过 HyperFrames 校验")

        bundle_meta = {
            "engine": "lanshu",
            "style": style,
            "kit": kit,
            "entry_html": "index.html",
            "duration_sec": round(story_duration, 3),
            "fps": 30,
            "width": 1920,
            "height": 1080,
            "beats_source": beats_source,
            "client_preprocess": bool(client_preprocess),
            "font_keys": font_keys,
        }
        (stage / "bundle_meta.json").write_text(json.dumps(bundle_meta, ensure_ascii=False, indent=2), encoding="utf-8")
        archive = _pack_directory_to_tar_gz(stage, work / "timeline-bundle.tar.gz")
    finally:
        shutil.rmtree(stage, ignore_errors=True)

    # Pick cover timestamp matching lanshu_video.render_covers
    beats = storyboard.get("beats") or []
    target_beat = next((b for b in beats if b.get("kind") not in ("opening", "close")), beats[0] if beats else {})
    cue_at = target_beat.get("cue_at")
    if not isinstance(cue_at, (int, float)):
        cue_at = target_beat.get("start", 0.0)
    cover_at_sec = min(
        max(0.0, float(target_beat.get("end", 1.0)) - 0.01),
        max(float(target_beat.get("start", 0.0)), float(cue_at)) + 0.35,
    ) if target_beat else None

    generic_title = str(spec.get("generic_title") or spec.get("title") or "").strip()
    cover_title = options.get("cover") or spec.get("title") or generic_title or spec.get("cover") or ""
    return {
        "engine": "lanshu",
        "entry_html": "index.html",
        "bundle_archive": archive,
        "audio_file": audio_file,
        "duration_sec": round(story_duration, 3),
        "cover_title": cover_title,
        "cover_at_sec": cover_at_sec,
        "client_preprocess": bool(client_preprocess),
        "render_meta": {
            "lanshu_engine": "client_hyperframes",
            "beats_source": beats_source,
            "timing": (
                "client_word_alignment_pending"
                if client_preprocess
                else ("offline_word_alignment" if aligned_words else "measured_narration_segments")
            ),
            "storyboard_source": storyboard.get("source", "rule_storyboard"),
            "style": style,
            "resolution": "1920x1080",
            "aspect_ratio": "16:9",
            "fps": 30,
            "client_preprocess": bool(client_preprocess),
            "duration": round(story_duration, 3),
        },
    }


def prepare_pixel_bundle(work: Path, spec: dict[str, Any]) -> dict[str, Any]:
    """Stage compact Jaycen v5 Pixel Explainer bundle (job.json + captions.json + storyboard.json + narration.m4a)."""
    work = Path(work).resolve()
    voice_wav = work / "narration.wav"
    if not voice_wav.is_file():
        raise RuntimeError("缺少 narration.wav 配音文件")
    with wave.open(str(voice_wav), "rb") as wf:
        duration = wf.getnframes() / float(wf.getframerate())

    captions_path = work / "captions.json"
    if not captions_path.is_file():
        raise RuntimeError("缺少 captions.json 字幕时间轴")

    ffmpeg_bin = _resolve_ffmpeg_bin()
    audio_m4a = _resolve_client_narration_audio(work, voice_wav, ffmpeg_bin)

    stage = work / "_client_pixel_stage"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True, exist_ok=True)
    try:
        (stage / "job.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
        shutil.copyfile(captions_path, stage / "captions.json")
        sb_path = work / "storyboard.json"
        if sb_path.is_file():
            shutil.copyfile(sb_path, stage / "storyboard.json")
        archive = _pack_directory_to_tar_gz(stage, work / "pixel-bundle.tar.gz")
    finally:
        shutil.rmtree(stage, ignore_errors=True)

    aspect_ratio = str(spec.get("aspect_ratio") or "16:9")
    return {
        "engine": "pixel",
        "entry_html": "",
        "bundle_archive": archive,
        "audio_file": audio_m4a,
        "duration_sec": round(duration, 3),
        "cover_title": str(spec.get("generic_title") or spec.get("title") or "像素科普讲解").strip(),
        "cover_at_sec": None,
        "client_preprocess": False,
        "aspect_ratio": aspect_ratio,
        "render_meta": {
            "pixel_engine": "jaycen-v5-acting-full" if aspect_ratio == "16:9" else "pixkit",
            "aspect_ratio": aspect_ratio,
            "resolution": "1920x1080" if aspect_ratio == "16:9" else "720x1280",
            "fps": 30 if aspect_ratio == "16:9" else 24,
            "duration": round(duration, 3),
        },
    }


def prepare_timeline_bundle(
    scheme: str,
    work: Path,
    spec: dict[str, Any],
    *,
    node_info: dict[str, Any] | None = None,
    client_preprocess: bool | None = None,
) -> dict[str, Any]:
    norm = str(scheme or "").strip().lower()
    if norm == "flat":
        use_cp = client_supports_preprocess(node_info, "flat_audio") if client_preprocess is None else bool(client_preprocess)
        return prepare_flat_bundle(work, spec, client_preprocess=use_cp)
    if norm == "markmap":
        use_cp = (
            (client_supports_preprocess(node_info, "markmap_measure") and client_supports_preprocess(node_info, "markmap_audio"))
            if client_preprocess is None
            else bool(client_preprocess)
        )
        return prepare_markmap_bundle(work, spec, client_preprocess=use_cp)
    if norm == "lanshu":
        use_cp = (
            (client_supports_preprocess(node_info, "lanshu_audio") and client_supports_preprocess(node_info, "lanshu_asr"))
            if client_preprocess is None
            else bool(client_preprocess)
        )
        return prepare_lanshu_bundle(work, spec, client_preprocess=use_cp)
    if norm == "pixel":
        return prepare_pixel_bundle(work, spec)
    raise ValueError(f"不支持的厚客户端时间轴视频方案: {scheme}")


def build_timeline_dispatch_payload(
    *,
    data_dir: Path,
    job_id: str,
    bundle_info: dict[str, Any],
    node_info: dict[str, Any],
    render_tier: str = "final",
    max_duration_sec: float | None = None,
    generate_covers: bool = True,
    upload_to_server: bool = True,
    parallel_chunks: int | None = None,
) -> dict[str, Any]:
    """Build audited Execution Plan, `media_refs`, `ensure_packs`, and `cloud_upload` spec for `skill_plan_run`."""
    from .render_profiles import DEMO_PROFILE_SPEC, resolve_render_spec

    engine = str(bundle_info["engine"])
    bundle_archive = Path(bundle_info["bundle_archive"])
    audio_file = Path(bundle_info["audio_file"])
    eff_tier = "demo" if str(render_tier or "final").lower() == "demo" else "final"
    render_spec = resolve_render_spec(
        render_tier=eff_tier,
        modality="video",
        aspect_ratio="16:9",
        platform_preset=None if eff_tier == "demo" else "channels_landscape_1080p",
    )

    bundle_asset_id = f"timeline_bundle__{job_id}__{bundle_archive.name}"
    audio_asset_id = f"timeline_bundle__{job_id}__{audio_file.name}"
    media_refs = [
        {
            "token": f"$ASSET:{bundle_asset_id}",
            "asset_id": bundle_asset_id,
            "filename": bundle_archive.name,
            "sha256": _sha256_file(bundle_archive),
            "size_bytes": bundle_archive.stat().st_size,
            "download_path": f"/internal/agents/assets/{bundle_asset_id}",
        },
        {
            "token": f"$ASSET:{audio_asset_id}",
            "asset_id": audio_asset_id,
            "filename": audio_file.name,
            "sha256": _sha256_file(audio_file),
            "size_bytes": audio_file.stat().st_size,
            "download_path": f"/internal/agents/assets/{audio_asset_id}",
        },
    ]

    cover_cfg: dict[str, Any] = {"enabled": False}
    if generate_covers:
        cover_cfg = {
            "enabled": True,
            "title": str(bundle_info.get("cover_title") or ""),
            "ratios": ["portrait", "landscape"],
        }
        if bundle_info.get("cover_at_sec") is not None:
            cover_cfg["at_sec"] = float(bundle_info["cover_at_sec"])

    if engine == "pixel":
        aspect = str(bundle_info.get("aspect_ratio") or "16:9")
        render_spec = resolve_render_spec(
            render_tier=eff_tier,
            modality="video",
            aspect_ratio=aspect,
            platform_preset=None if eff_tier == "demo" else ("channels_landscape_1080p" if aspect == "16:9" else "douyin_portrait_1080p"),
        )
        step_params = {
            "engine": "pixel",
            "render_tier": eff_tier,
            "bundle_archive": f"$ASSET:{bundle_asset_id}",
            "audio_file": f"$ASSET:{audio_asset_id}",
            "aspect_ratio": aspect,
            "width": int(render_spec["width"]),
            "height": int(render_spec["height"]),
            "fps": int(render_spec["fps"]),
            "duration_sec": float(bundle_info.get("duration_sec") or 5.0),
            "covers": cover_cfg,
        }
        pack_reqs = {
            "pack-media-core": "^1.0.0",
            "pack-pixel-jaycen": "^1.1.1",
        }
        optional_packs = ["pack-fonts-cjk"]
        installed_packs = node_info.get("installed_packs") or {}
        plan = {
            "protocol_version": "v2",
            "job_id": job_id,
            "skill_id": "copy-pixel-explainer",
            "pack_requirements": pack_reqs,
            "optional_packs": optional_packs,
            "steps": [
                {
                    "step_id": "render_video",
                    "op": "render.pixel_video",
                    "params": step_params,
                },
                {
                    "step_id": "probe_output",
                    "op": "media.probe",
                    "params": {"input_file": "@step:render_video.video_path"},
                },
            ],
        }
    else:
        step_params = {
            "engine": engine,
            "render_tier": eff_tier,
            "bundle_archive": f"$ASSET:{bundle_asset_id}",
            "audio_file": f"$ASSET:{audio_asset_id}",
            "entry_html": str(bundle_info.get("entry_html") or "index.html"),
            "canvas_width": 1920,
            "canvas_height": 1080,
            "width": int(render_spec["width"]),
            "height": int(render_spec["height"]),
            "fps": int(render_spec["fps"]),
            "duration_sec": float(bundle_info.get("duration_sec") or 5.0),
            "covers": cover_cfg,
        }
        if eff_tier == "demo":
            step_params["encode"] = {
                "frame_format": "jpeg",
                "jpeg_quality": 78,
                "crf": int(render_spec["crf"]),
                "preset": str(render_spec["ffmpeg_preset"]),
                "target_bitrate_kbps": int(render_spec["target_bitrate_kbps"]),
                "audio_bitrate_kbps": int(DEMO_PROFILE_SPEC["video"]["audio_bitrate_kbps"]),
                "audio_channels": 1,
            }
            if max_duration_sec is not None and max_duration_sec > 0:
                step_params["max_duration_sec"] = float(max_duration_sec)
        if parallel_chunks is not None:
            step_params["parallel_chunks"] = int(parallel_chunks)

        pack_reqs = {
            "pack-media-core": "^1.0.0",
            "pack-web-render": "^1.0.0",
        }
        optional_packs = ["pack-fonts-web", "pack-fonts-cjk"]
        if engine == "flat" and bundle_info.get("client_preprocess"):
            optional_packs.append("pack-audio-assets")
        if engine == "lanshu" and bundle_info.get("client_preprocess"):
            optional_packs.append("pack-asr-local")
        has_eligible_browser = any(
            isinstance(b, dict) and b.get("eligible")
            for b in (node_info.get("system_browsers") or [])
        )
        installed_packs = node_info.get("installed_packs") or {}
        if not has_eligible_browser and "pack-browser-shell" not in installed_packs:
            optional_packs.append("pack-browser-shell")

        plan = {
            "protocol_version": "v2",
            "job_id": job_id,
            "skill_id": f"workshop-timeline-video-{engine}",
            "pack_requirements": pack_reqs,
            "optional_packs": optional_packs,
            "steps": [
                {
                    "step_id": "render_video",
                    "op": "render.timeline_video",
                    "params": step_params,
                },
                {
                    "step_id": "probe_output",
                    "op": "media.probe",
                    "params": {"input_file": "@step:render_video.video_path"},
                },
            ],
        }
    audit_execution_plan(plan)

    # Resolve missing or outdated packs for lazy auto-download / hot-upgrade on the thick client
    catalog = load_pack_catalog(data_dir)
    plat_key = str(node_info.get("platform_key") or catalog.get("host_platform") or "")
    ensure_packs: list[dict[str, Any]] = []
    for pack_id in list(pack_reqs.keys()) + optional_packs:
        is_req = pack_id in pack_reqs
        vspec = pack_reqs.get(pack_id) if is_req else None
        pack_entry = (catalog.get("packs") or {}).get(pack_id) or {}
        latest_ver = str(pack_entry.get("latest_version") or (STANDARD_PACK_SPECS.get(pack_id) or {}).get("default_version") or "")
        if installed_pack_satisfies(installed_packs, pack_id, target_version=latest_ver or None, version_spec=vspec):
            continue
        arts = pack_entry.get("artifacts") or {}
        art = arts.get(plat_key) or arts.get("noarch")
        art_outdated = bool(
            art and latest_ver and not installed_pack_satisfies({pack_id: {"version": art.get("version")}}, pack_id, target_version=latest_ver, version_spec=vspec)
        )
        if (not art or art_outdated) and not (STANDARD_PACK_SPECS.get(pack_id) or {}).get("optional_only"):
            art = ensure_pack_artifact(data_dir, pack_id, plat_key)
        if art and not installed_pack_satisfies(installed_packs, pack_id, target_version=str(art.get("version") or ""), version_spec=vspec):
            ensure_packs.append({
                "pack_id": pack_id,
                "version": art["version"],
                "platform_key": art.get("platform") or plat_key or "noarch",
                "sha256": art["sha256"],
                "size_bytes": art["size_bytes"],
                "download_path": art["download_path"],
                "required": is_req,
            })
        elif is_req and not installed_pack_satisfies(installed_packs, pack_id, target_version=latest_ver or None, version_spec=vspec):
            from .demo_storage import get_workshop_cos_client
            if get_workshop_cos_client(data_dir) is not None:
                raise RuntimeError(
                    f"必需工具包 {pack_id}@{latest_ver or 'latest'}（平台 {plat_key or 'unknown'}）尚未预置到 COS，"
                    "已禁止在用户执行任务时在线现打。请管理员提前构建并上传至 COS 后重试。"
                )

    cloud_upload: dict[str, Any] = {"enabled": False}
    if upload_to_server:
        targets: dict[str, Any] = {
            "video": {
                "server_path": f"/internal/agents/pixel-media/{job_id}/artifact/video",
                "content_type": "video/mp4",
            }
        }
        if generate_covers:
            targets["portrait"] = {
                "server_path": f"/internal/agents/pixel-media/{job_id}/artifact/portrait",
                "content_type": "image/png",
            }
            targets["landscape"] = {
                "server_path": f"/internal/agents/pixel-media/{job_id}/artifact/landscape",
                "content_type": "image/png",
            }
        cloud_upload = {"enabled": True, "targets": targets}

    return {
        "job_id": job_id,
        "plan": plan,
        "ensure_packs": ensure_packs,
        "media_refs": media_refs,
        "cloud_upload": cloud_upload,
    }


def _split_text_to_caption_chunks(text: str) -> list[str]:
    """Split narration body into balanced subtitle chunks for deterministic caption alignment."""
    raw = re.sub(r"\r\n?", "\n", str(text or "")).strip()
    if not raw:
        return ["欢迎收看本期讲解"]
    parts = [p.strip() for p in re.split(r"(?<=[。！？!?；;\n])", raw) if p.strip()]
    chunks: list[str] = []
    for part in parts:
        cleaned = re.sub(r"\s+", " ", part).strip()
        if not cleaned:
            continue
        if len(cleaned) <= 28:
            chunks.append(cleaned)
            continue
        sub_parts = [s.strip() for s in re.split(r"(?<=[，,、：:])", cleaned) if s.strip()]
        buf = ""
        for sp in sub_parts:
            if buf and len(buf) + len(sp) > 28:
                chunks.append(buf)
                buf = sp
            else:
                buf += sp
        if buf:
            chunks.append(buf)
    return chunks or [raw[:28]]


def _write_proportional_captions(text: str, duration_sec: float, captions_path: Path) -> list[list[Any]]:
    chunks = _split_text_to_caption_chunks(text)
    weights = [max(2, len(re.sub(r"\s+", "", c))) for c in chunks]
    total_w = float(sum(weights)) or 1.0
    t = 0.0
    rows: list[list[Any]] = []
    for idx, (chunk, w) in enumerate(zip(chunks, weights)):
        end_t = duration_sec if idx == len(chunks) - 1 else round(t + duration_sec * (w / total_w), 3)
        if end_t <= t + 0.08:
            end_t = round(t + 0.08, 3)
        rows.append([round(t, 3), round(min(duration_sec, end_t), 3), chunk])
        t = end_t
    captions_path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return rows


def prepare_workshop_timeline_inputs(
    app,
    db,
    user_id: str,
    work: Path,
    *,
    scheme: str,
    title: str,
    source_text: str,
    options: dict[str, Any] | None = None,
    audio_source_path: Path | None = None,
    progress_cb: Any = None,
    node_info: dict[str, Any] | None = None,
    ignore_cache: bool = False,
) -> dict[str, Any]:
    """Prepare narration.wav, captions.json, AI storyboard, and lightweight bundle for Local Workshop.

    Supports all three native audio engines (MiniMax / Chanjing OpenAPI / Custom uploaded MP3+SRT),
    plus full native director/markmap/transition options for 1-to-1 parity with PixelMediaPanel.
    """
    from ..db import User
    from ..integrations import minimax_tts
    from ..minimax_voice import default_user_voice, resolve_job_minimax_config
    from ..chanjing_voice import resolve_chanjing_audio_credentials_for_job
    from ..pixel_media import (
        CHANJING_AUDIO_VOICES,
        direct_video_inputs,
        generate_chanjing_narration,
        generate_minimax_narration,
        require_video_director,
    )
    from scripts.markmap_runtime import ingest_custom_audio_and_srt
    from .stage_cache import (
        compute_stage_fingerprint,
        file_sha256,
        get_cached_stage,
        save_cached_stage,
    )

    def _emit(stage: str, pct: int, label: str) -> None:
        if callable(progress_cb):
            try:
                progress_cb(stage, pct, label)
            except Exception:
                pass

    opts = dict(options or {})
    work = Path(work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    narration_wav = work / "narration.wav"
    captions_path = work / "captions.json"
    cache_data_dir = Path(getattr(getattr(app, "state", None), "data_dir", work.parent.parent))
    reused_stages: list[str] = []
    stage_fingerprints: dict[str, str] = {}
    dirty_cache_warnings: list[str] = []

    default_variant = {"flat": "vector", "markmap": "mindmap", "lanshu": "editorial", "pixel": "arcade"}.get(scheme, "vector")
    spec: dict[str, Any] = {
        "title": str(title or "").strip()[:60],
        "body": str(source_text or "").strip(),
        "scheme": scheme,
        "variant": str(opts.get("variant") or default_variant),
        "aspect_ratio": "16:9",
        "prompt": str(opts.get("prompt") or opts.get("custom_instructions") or ""),
        "voice": str(opts.get("voice") or "minimax"),
    }
    if opts.get("minimax_voice_id"):
        spec["minimax_voice_id"] = str(opts["minimax_voice_id"]).strip()
    if opts.get("chanjing_voice_id"):
        spec["chanjing_voice_id"] = str(opts["chanjing_voice_id"]).strip()
    if opts.get("chanjing_voice_source") is not None:
        try:
            spec["chanjing_voice_source"] = int(opts["chanjing_voice_source"])
        except (TypeError, ValueError):
            pass
    if opts.get("pronunciations"):
        spec["pronunciations"] = opts["pronunciations"]
    if opts.get("owner_persona") and isinstance(opts["owner_persona"], dict):
        spec["owner_persona"] = dict(opts["owner_persona"])
    if opts.get("cover_ratios") and isinstance(opts["cover_ratios"], list):
        spec["cover_ratios"] = list(opts["cover_ratios"])
    if opts.get("transition_person"):
        spec["transition_person"] = str(opts["transition_person"]).strip()
    if opts.get("transition_gender"):
        spec["transition_gender"] = str(opts["transition_gender"]).strip()
    if opts.get("public_avatar_id"):
        spec["public_avatar_id"] = str(opts["public_avatar_id"]).strip()
    if opts.get("brand_primary_color"):
        spec["brand_primary_color"] = str(opts["brand_primary_color"]).strip()
    if opts.get("brand_surface_mode"):
        spec["brand_surface_mode"] = str(opts["brand_surface_mode"]).strip()

    spec["quality"] = "refined" if opts.get("quality") == "refined" else "ai"
    spec["markmap_style"] = "rich" if opts.get("markmap_style") == "rich" else "clean"
    if "markmap_badge_enabled" in opts:
        spec["markmap_badge_enabled"] = bool(opts.get("markmap_badge_enabled"))
    if opts.get("markmap_badge_org"):
        spec["markmap_badge_org"] = str(opts["markmap_badge_org"]).strip()[:40]
    if opts.get("markmap_badge_license"):
        spec["markmap_badge_license"] = str(opts["markmap_badge_license"]).strip()[:40]
    custom_outline_md = str(opts.get("custom_outline_md") or "").strip()
    if scheme == "markmap" and custom_outline_md:
        from scripts.markmap_runtime import sanitize_outline_md

        clean_outline = sanitize_outline_md(custom_outline_md, fallback_title=spec["title"])
        if clean_outline:
            (work / "markmap_outline.md").write_text(clean_outline + "\n", encoding="utf-8")
            spec["custom_outline_provided"] = True

    def _tts_stage(_st: str, pct: int, *_rest: Any) -> None:
        _emit("narrating", min(44, max(18, int(pct))), "云端正在合成口播配音与字幕时间轴…")

    srt_src: Path | None = None
    raw_srt = str(opts.get("custom_srt_path") or "").strip()
    if raw_srt and Path(raw_srt).is_file():
        srt_src = Path(raw_srt)
    elif opts.get("custom_srt_asset_id"):
        cand_srt = Path(app.state.data_dir) / "assets" / str(opts["custom_srt_asset_id"])
        if cand_srt.is_file():
            srt_src = cand_srt

    # Pre-resolve TTS fingerprint before calling external TTS
    tts_fp = compute_stage_fingerprint(
        "tts_narration",
        {
            "body": spec["body"],
            "voice": spec["voice"],
            "minimax_voice_id": spec.get("minimax_voice_id") or "",
            "chanjing_voice_id": spec.get("chanjing_voice_id") or "",
            "user_id": user_id or "",
        },
    )
    stage_fingerprints["tts_narration"] = tts_fp

    # Use the supplied narration or cross-task stage cache before synthesizing TTS.
    if audio_source_path is not None and Path(audio_source_path).is_file():
        _emit("narrating", 20, "正在解析自录配音与字幕时间轴…")
        try:
            ingest_custom_audio_and_srt(
                Path(audio_source_path),
                srt_path=srt_src,
                draft_body=spec["body"],
                use_draft_script=bool(opts.get("use_draft_script", True)),
                work_dir=work,
            )
        except Exception as ingest_exc:
            LOG.warning("ingest_custom_audio_and_srt fallback to proportional captions: %s", ingest_exc)
            ffmpeg_bin = _resolve_ffmpeg_bin()
            subprocess.run(
                [
                    ffmpeg_bin, "-y", "-v", "error", "-nostdin",
                    "-i", str(audio_source_path),
                    "-vn", "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le",
                    str(narration_wav),
                ],
                check=True,
                timeout=180,
            )
            with wave.open(str(narration_wav), "rb") as wf:
                dur = wf.getnframes() / float(wf.getframerate())
            if not captions_path.is_file():
                _write_proportional_captions(spec["body"], dur, captions_path)
    elif not narration_wav.is_file() or not captions_path.is_file():
        cached_tts = get_cached_stage(cache_data_dir, "tts_narration", tts_fp, ignore_cache=ignore_cache)
        if cached_tts is not None:
            shutil.copy2(cached_tts["files"]["narration.wav"], narration_wav)
            shutil.copy2(cached_tts["files"]["captions.json"], captions_path)
            reused_stages.append("tts_narration")
            if cached_tts.get("dirty_warning"):
                dirty_cache_warnings.append("配音阶段缓存关联的渲染已连续失败，如再次失败建议勾选忽略缓存重做")
            _emit("narrating", 42, "⚡ 已命中跨任务配音缓存（0 TTS 消耗）…")
        else:
            require_video_director(app, spec)
            _emit("narrating", 18, "云端正在合成口播配音与字幕时间轴…")
            tts_done = False
            try:
                secrets = getattr(app.state, "secrets", None)
                req_voice = str(spec.get("voice") or "minimax").strip().lower()
                if req_voice in CHANJING_AUDIO_VOICES:
                    if db is None or secrets is None:
                        raise RuntimeError("蝉镜音频服务未就绪，请检查系统音频配置")
                    if req_voice == "chanjing" and int(spec.get("chanjing_voice_source") or 0) == 1:
                        raise RuntimeError("蝉镜主站个人音色（source=1）仅支持数字人口播直出，动画方案请改选公共音色或 OpenAPI 定制音色")
                    cj_scope = str(opts.get("chanjing_credential_scope") or "auto").strip() or "auto"
                    cj_creds = resolve_chanjing_audio_credentials_for_job(db, user_id, cj_scope, secrets)
                    if not cj_creds and cj_scope != "system":
                        cj_creds = resolve_chanjing_audio_credentials_for_job(db, user_id, "system", secrets)
                    if not cj_creds:
                        raise RuntimeError("缺少可用的蝉镜音频服务凭证，请在「系统设置 → 蝉镜音频」配置并通过测试")
                    generate_chanjing_narration(work, spec, cj_creds, _tts_stage)
                    tts_done = narration_wav.is_file() and captions_path.is_file()
                elif secrets is not None:
                    from ..minimax_voice import list_user_voices, resolve_voice_for_user

                    credential_scope = str(opts.get("minimax_credential_scope") or "auto").strip() or "auto"
                    resolved_voice_id = str(spec.get("minimax_voice_id") or "").strip()
                    voice_record_id = str(opts.get("minimax_voice_record_id") or "").strip()
                    if db is not None and user_id:
                        try:
                            user_obj = db.get(User, user_id)
                            if user_obj is not None:
                                matched_voice = None
                                if voice_record_id:
                                    matched_voice = resolve_voice_for_user(db, user_obj, voice_record_id)
                                elif resolved_voice_id:
                                    matched_voice = next(
                                        (v for v in list_user_voices(db, user_obj) if str(v.get("voice_id") or "") == resolved_voice_id),
                                        None,
                                    )
                                elif not resolved_voice_id and str(spec.get("voice") or "").strip().lower() == "minimax":
                                    matched_voice = default_user_voice(db, user_obj)
                                if matched_voice and matched_voice.get("voice_id"):
                                    v_scope = str(matched_voice.get("credential_scope") or "system").strip() or "system"
                                    v_cfg = resolve_job_minimax_config(db, user_id, v_scope, secrets)
                                    if minimax_tts.minimax_ready(v_cfg, secrets):
                                        resolved_voice_id = str(matched_voice["voice_id"]).strip()
                                        credential_scope = v_scope
                        except Exception:
                            pass

                    mm_cfg = resolve_job_minimax_config(db, user_id, credential_scope, secrets)
                    if not minimax_tts.minimax_ready(mm_cfg, secrets) and credential_scope != "auto":
                        mm_cfg = resolve_job_minimax_config(db, user_id, "auto", secrets)
                    if minimax_tts.minimax_ready(mm_cfg, secrets):
                        if not resolved_voice_id:
                            cfg_vid = str(mm_cfg.get("voice_id") or "").strip()
                            if cfg_vid:
                                resolved_voice_id = cfg_vid
                        if not resolved_voice_id:
                            raw_voice = str(spec.get("voice") or "").strip().lower()
                            gender = raw_voice if raw_voice in ("male", "female") else "female"
                            resolved_voice_id = minimax_tts.default_system_voice(gender)
                        spec["minimax_voice_id"] = resolved_voice_id

                        generate_minimax_narration(work, spec, mm_cfg, secrets, _tts_stage)
                        tts_done = narration_wav.is_file() and captions_path.is_file()
            except Exception as exc:
                LOG.exception("prepare_workshop_timeline_inputs 口播配音失败 (scheme=%s, user_id=%s)", scheme, user_id)
                detail = str(exc).strip()
                msg = f"口播配音失败：{detail[:400]}" if detail else "口播配音失败，请检查音频服务或上传录音"
                raise RuntimeError(msg) from exc
            if not tts_done:
                raise RuntimeError("缺少有效配音，请配置音频服务或上传录音")
            try:
                save_cached_stage(
                    cache_data_dir,
                    "tts_narration",
                    tts_fp,
                    files={"narration.wav": narration_wav, "captions.json": captions_path},
                    meta={"voice": spec["voice"], "minimax_voice_id": spec.get("minimax_voice_id") or ""},
                )
            except Exception:
                LOG.debug("保存配音阶段缓存跳过", exc_info=True)
    else:
        reused_stages.append("tts_narration")
        _emit("narrating", 42, "已复用现有配音与字幕时间轴…")

    has_reusable_plan = (
        (scheme == "flat" and ((work / "flat_plan.json").is_file() or (work / "flat_canvas_scene.js").is_file()))
        or (scheme == "lanshu" and (work / "storyboard.json").is_file())
        or (scheme == "markmap" and (work / "markmap_outline.md").is_file())
    )
    if opts.get("_skip_director") and has_reusable_plan:
        _emit("directing", 68, "已复用现有分镜，正在应用新配色方案…")
    else:
        # Stage 2: AI storyboard / outline direction with cross-task fingerprint cache
        sb_file_candidates = {
            "flat": ("flat_plan.json",),
            "markmap": ("markmap_outline.md", "markmap_ai_plan.json"),
            "lanshu": ("storyboard.json", "custom_beats.js"),
            "pixel": ("script_orchestration.json", "storyboard.json"),
        }.get(scheme, ("storyboard.json",))
        captions_sha = file_sha256(captions_path) if captions_path.is_file() else ""
        sb_fp = compute_stage_fingerprint(
            "ai_storyboard",
            {
                "title": spec["title"],
                "body": spec["body"],
                "captions_sha256": captions_sha,
                "scheme": scheme,
                "variant": spec["variant"],
                "aspect_ratio": spec["aspect_ratio"],
                "prompt": spec["prompt"],
                "quality": spec["quality"],
                "markmap_style": spec["markmap_style"],
                "markmap_badge_enabled": spec.get("markmap_badge_enabled"),
            },
        )
        stage_fingerprints["ai_storyboard"] = sb_fp
        cached_sb = get_cached_stage(cache_data_dir, "ai_storyboard", sb_fp, ignore_cache=ignore_cache)
        if cached_sb is not None and cached_sb.get("files"):
            for fname, src_f in cached_sb["files"].items():
                shutil.copy2(src_f, work / Path(fname).name)
            reused_stages.append("ai_storyboard")
            if cached_sb.get("dirty_warning"):
                dirty_cache_warnings.append("AI 分镜缓存关联的渲染已连续失败，建议勾选「忽略缓存重做」重新生成分镜")
            _emit("directing", 68, "⚡ 已命中跨任务 AI 分镜缓存（0 LLM 消耗）…")
        else:
            require_video_director(app, spec)
            _emit("directing", 50, "AI 导演正在编排分镜与动画时间轴…")
            direct_video_inputs(app, work, spec, lambda _, pct: _emit("directing", max(50, pct), "正在校验分镜…"))
            produced_sb = {
                fname: work / fname
                for fname in sb_file_candidates
                if (work / fname).is_file() and (work / fname).stat().st_size > 2
            }
            if produced_sb:
                try:
                    save_cached_stage(
                        cache_data_dir,
                        "ai_storyboard",
                        sb_fp,
                        files=produced_sb,
                        meta={"scheme": scheme, "variant": spec["variant"]},
                    )
                except Exception:
                    LOG.debug("保存分镜阶段缓存跳过", exc_info=True)

    _emit("bundling", 74, "正在打包渲染舞台资源与混音…")
    bundle = prepare_timeline_bundle(scheme, work, spec, node_info=node_info)
    bundle["reused_stages"] = reused_stages
    bundle["stage_fingerprints"] = stage_fingerprints
    bundle["dirty_cache_warnings"] = dirty_cache_warnings
    _emit("dispatching", 88, "云端准备完成，正在派发渲染…")
    return bundle
