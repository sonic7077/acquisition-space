"""Bridge layer integrating Jaycen v5.0 (film_kit, hongguo_kit, scene_kit, chart_kit, motion_kit, audio_kit)
into the system's pixel short-video renderer (arcade / console / quest).
"""
from __future__ import annotations

import logging
import math
import os
from pathlib import Path
import random
import subprocess
import sys
import wave

import numpy as np
from PIL import Image, ImageDraw

LOG = logging.getLogger(__name__)

UPSTREAM_DIR = Path(__file__).resolve().parent / "jaycen_upstream"
ZPIX_FONT = UPSTREAM_DIR / "fonts" / "Zpix.ttf"
SWEET_SEPTEMBER_BGM = UPSTREAM_DIR / "assets" / "sweet-september.mp3"

_MODS: dict[str, object] | None = None


def jaycen_ready() -> bool:
    """Return True when the vendored Jaycen v5.0 pixel kit, Zpix font, and BGM are all present."""
    required = (
        UPSTREAM_DIR / "film_kit.py",
        UPSTREAM_DIR / "hongguo_kit.py",
        UPSTREAM_DIR / "scene_kit.py",
        UPSTREAM_DIR / "motion_kit.py",
        UPSTREAM_DIR / "chart_kit.py",
        UPSTREAM_DIR / "audio_kit.py",
        ZPIX_FONT,
        SWEET_SEPTEMBER_BGM,
    )
    return all(p.is_file() for p in required)


def _load_modules() -> dict[str, object]:
    global _MODS
    if _MODS is not None:
        return _MODS
    if ZPIX_FONT.is_file():
        os.environ.setdefault("FILM_KIT_FONT", str(ZPIX_FONT))
    up_str = str(UPSTREAM_DIR)
    if up_str not in sys.path:
        sys.path.insert(0, up_str)
    import audio_kit  # type: ignore
    import chart_kit  # type: ignore
    import film_kit  # type: ignore
    import hongguo_kit  # type: ignore
    import motion_kit  # type: ignore
    import scene_kit  # type: ignore

    if ZPIX_FONT.is_file():
        hongguo_kit.set_font(str(ZPIX_FONT))
    _MODS = {
        "FK": film_kit,
        "HK": hongguo_kit,
        "SK": scene_kit,
        "MK": motion_kit,
        "CK": chart_kit,
        "AK": audio_kit,
    }
    return _MODS


def _ambient_dust(img: Image.Image, t: float, accent: tuple[int, int, int], seed: int = 5) -> Image.Image:
    """Jaycen v5 chapter-tinted floating dust strictly over dark background regions (zero camera drift)."""
    out = img.convert("RGB")
    d = ImageDraw.Draw(out)
    px = out.load()
    rng = random.Random(seed)
    tr = (
        int(accent[0] * 0.78 + 255 * 0.22),
        int(accent[1] * 0.78 + 255 * 0.22),
        int(accent[2] * 0.78 + 255 * 0.22),
    )
    lw, lh = out.size
    for _ in range(34):
        bx = rng.uniform(6, lw - 6)
        by = rng.uniform(34, lh - 38)
        sp = rng.uniform(5, 13)
        ph = rng.uniform(0, 6.28)
        x = 6 + (bx + t * sp * 0.52) % (lw - 12)
        y = by + 4.0 * math.sin(t * 0.85 + ph)
        xi, yi = int(x), int(y)
        if not (0 <= xi < lw - 1 and 0 <= yi < lh - 1):
            continue
        r0, g0, b0 = px[xi, yi]
        if r0 + g0 + b0 > 300:
            continue
        a = 0.26 + 0.45 * abs(math.sin(t * 1.65 + ph))
        d.rectangle(
            [xi, yi, xi + 1, yi + 1],
            fill=(
                int(r0 + (tr[0] - r0) * a),
                int(g0 + (tr[1] - g0) * a),
                int(b0 + (tr[2] - b0) * a),
            ),
        )
    return out.convert("RGBA")


def _render_arcade_v5(mods, layout: str, scene_bg: str, t: float, start: float, end: float,
                      trigger: float, beat: dict, accent: tuple[int, int, int], part: int) -> Image.Image:
    """Arcade upgraded with Jaycen v5 Hongguo acting stage (night_stage, interior_bg, signpost, person_react, react_icon, callout)."""
    HK = mods["HK"]
    MK = mods["MK"]
    use_interior = layout in ("steps", "chalk", "formula", "receipt", "bars") or scene_bg in ("study", "classroom", "office")
    if use_interior:
        img, d = HK.interior_bg(t, wall_seed=41 + part * 17)
    else:
        spot_x = 96 if layout in ("hero", "dialogue") else (240 if layout in ("warning", "summary", "number") else 112)
        img, d = HK.night_stage(t, spot_x=spot_x)

    u_in = HK.ramp(t, start + 0.08, 0.45)
    u_trig = HK.ramp(t, trigger, 0.7)
    mid_t = start + (end - start) * 0.55

    if layout == "hero":
        HK.bust_mom(d, 74, 152, t)
        HK.signpost(d, 378, 128, 76, 36, rise_u=u_in, lit=1.0 if t >= trigger else 0.0)
        if t >= trigger:
            HK.react_icon(d, 118, 112, HK.ramp(t, trigger, 1.0), "!")
            HK.callout(d, 412, 116, HK.ramp(t, trigger, 0.8))
    elif layout == "compare":
        HK.person_react(d, 64, 214, t, seed=0.2, coat=(92, 108, 134), hair=(62, 54, 48),
                        walk=False, kind="parent", t0=trigger, act="shake", dur=0.9)
        HK.person_react(d, 416, 214, t, seed=1.1, coat=(58, 126, 98), hair=(42, 46, 56),
                        walk=False, kind="broker", t0=trigger + 0.15, act="nod", dur=0.9)
        if t >= trigger + 0.15:
            HK.react_icon(d, 78, 174, HK.ramp(t, trigger + 0.15, 1.0), "x")
            HK.react_icon(d, 402, 174, HK.ramp(t, trigger + 0.25, 1.0), "!", flip=True)
    elif layout in ("number", "bars"):
        HK.person_react(d, 66, 214, t, seed=0.4, coat=(78, 98, 132), hair=(46, 42, 40),
                        walk=False, kind="broker", t0=trigger, act="point", dur=0.9)
        if u_in > 0:
            drop_off = int(22 * (1.0 - HK.ein(min(1.0, u_in))))
            HK.big_coin(d, 420, 194 - drop_off, r=11)
        if t >= trigger:
            HK.callout(d, 420, 168, HK.ramp(t, trigger, 0.85))
    elif layout == "warning":
        HK.person_react(d, 70, 212, t, seed=0.7, coat=(138, 74, 70), hair=(64, 58, 52),
                        walk=False, kind="parent", t0=trigger, act="stepback", dur=0.8)
        if t >= trigger:
            HK.react_icon(d, 86, 170, HK.ramp(t, trigger, 1.1), "!")
            HK.stamp_mark(d, 414, 178, "避坑", u=HK.ramp(t, trigger, 0.35))
    elif layout == "dialogue":
        HK.person_react(d, 76, 216, t, seed=0.3, coat=(96, 106, 130), hair=(208, 200, 186),
                        walk=False, kind="parent", t0=start + 0.3, act="nod", dur=0.8)
        HK.person_react(d, 404, 216, t, seed=1.4, coat=(58, 118, 138), hair=(44, 42, 48),
                        walk=False, kind="broker", t0=trigger, act="wave", dur=0.9)
        if t >= trigger:
            HK.react_icon(d, 92, 174, HK.ramp(t, trigger, 1.1), "?")
    elif layout == "summary":
        HK.person_react(d, 74, 214, t, seed=0.9, coat=(56, 122, 114), hair=(42, 46, 56),
                        walk=False, kind="broker", t0=trigger, act="wave", dur=1.0)
        HK.big_coin(d, 412, 196, r=10)
        if t >= trigger:
            HK.callout(d, 412, 166, HK.ramp(t, trigger, 0.8))
            MK.draw_burst(d, 240, 118, HK.ramp(t, trigger, 0.7))
    else:
        HK.person_react(d, 60, 216, t, seed=0.5 + part * 0.3, coat=(66, 112, 126), hair=(48, 46, 50),
                        walk=False, kind="broker", t0=trigger, act="point", dur=0.9)
        if t >= mid_t and end - start >= 3.0:
            HK.callout(d, 422, 182, HK.ramp(t, mid_t, 0.8))

    if u_trig > 0.05 and layout not in ("summary",):
        MK.draw_sparkle(d, 434, 72, u_trig)
    return _ambient_dust(img, t, accent, seed=11 + part)


def _render_console_v3(mods, layout: str, scene_bg: str, t: float, start: float, end: float,
                       trigger: float, beat: dict, accent: tuple[int, int, int], part: int) -> Image.Image:
    """Console upgraded with Jaycen v3 trading/boardroom skins + animated pixel chart_kit & motion_kit."""
    SK = mods["SK"]
    MK = mods["MK"]
    CK = mods["CK"]

    if layout in ("steps", "receipt", "chalk") or scene_bg in ("study", "office"):
        img, d = SK.boardroom_bg(t)
    elif layout in ("summary", "dialogue"):
        img, d = SK.city_bg(t)
    else:
        img, d = SK.trading_bg(t)

    u_in = MK.seg(t, start + 0.1, 0.65)
    u_trig = MK.seg(t, trigger, 0.65)

    # Subtle live pixel telemetry widgets positioned cleanly in side/bottom margins without clashing with 1080p cards
    if layout in ("bars", "number"):
        CK.gauge(d, 64, 194, 24, 0.76, u=u_in, value_text="", label="")
        if u_trig > 0.05:
            MK.draw_ring_tap(d, 428, 196, u_trig)
    elif layout in ("formula", "chalk"):
        CK.line_chart(d, 26, 162, 108, 220, [14, 19, 23, 31, 44], u=u_in, theme="dark", color="gold")
    elif layout == "warning":
        MK.draw_focus_box(d, 22, 168, 92, 222, u_trig, fill="#f25f5c", w=2)
    else:
        MK.draw_progress(d, 34, 226, 134, 234, u_in)
        if u_trig > 0.05:
            MK.draw_sparkle(d, 436, 188, u_trig)

    # Clear top-left scanlines/darkness softly so 1080p gold namecard stays high-contrast (no scanline artifacts)
    return _ambient_dust(img, t, accent, seed=29 + part)


def _render_quest_v3(mods, layout: str, scene_bg: str, t: float, start: float, end: float,
                     trigger: float, beat: dict, accent: tuple[int, int, int], part: int) -> Image.Image:
    """Quest upgraded with Jaycen v2/v3 Night Market A-shell (street_bg, hero_perform, draw_blob2, premium_box, policy, coins)."""
    FK = mods["FK"]
    SK = mods["SK"]
    MK = mods["MK"]

    use_street = layout in ("hero", "compare", "dialogue", "summary", "warning", "journey") or scene_bg in ("hall", "stage", "city")
    u_in = MK.seg(t, start + 0.12, 0.55)
    u_trig = MK.seg(t, trigger, 0.65)

    if use_street:
        img, d = FK.street_bg(t)
        act_kind = "raise" if layout in ("hero", "summary", "warning") else "point"
        FK.hero_perform(d, t, [(trigger, min(end, trigger + 1.3), act_kind)])
        blob_eyes = "alert" if layout == "warning" else ("blink" if int(t * 2) % 5 == 0 else "normal")
        FK.draw_blob2(d, t, squash=0.18 * math.sin(max(0.0, t - trigger) * 6.0) if t >= trigger else 0.0, eyes=blob_eyes)
        if layout in ("hero", "summary"):
            FK.draw_policy(d, 240, 212, t, glow=u_trig, seal=(t >= trigger), seal_u=u_trig)
        elif layout in ("compare", "warning"):
            FK.premium_box(d, 240, 214, lid_open=u_trig, t=t)
        if t >= trigger and layout in ("hero", "compare", "summary", "journey"):
            FK.flow_coins(d, [(126, 188), (240, 174), (356, 188)], t, trigger, end, n=5, speed=0.9, r=4)
        FK.dust(d, t)
        return img.convert("RGBA")

    if layout in ("receipt", "steps"):
        img, d = SK.desk_bg(t)
        FK.draw_coin_stack(d, 396, 444, 224, max(2, int(6 * u_in)))
    elif layout in ("bars", "number"):
        img, d = SK.city_bg(t)
        FK.flow_coins(d, [(56, 206), (112, 188)], t, start, end, n=4, speed=0.8, r=4)
    else:
        img, d = SK.desk_bg(t)
    if u_trig > 0.05:
        MK.draw_burst(d, 422, 186, u_trig)
    FK.dust(d, t)
    return img.convert("RGBA")


def render_jaycen_scene_lo(
    variant: str,
    layout: str,
    scene_bg: str,
    t: float,
    start: float,
    end: float,
    trigger: float,
    beat: dict,
    accent: tuple[int, int, int],
    *,
    part: int = 0,
    parts: int = 1,
) -> Image.Image | None:
    """Render an upgraded 480x270 logical RGBA frame using Jaycen v5.0 modules for 16:9 pixel videos."""
    if not jaycen_ready():
        return None
    try:
        mods = _load_modules()
        if variant == "console":
            return _render_console_v3(mods, layout, scene_bg, t, start, end, trigger, beat, accent, part)
        if variant == "quest":
            return _render_quest_v3(mods, layout, scene_bg, t, start, end, trigger, beat, accent, part)
        return _render_arcade_v5(mods, layout, scene_bg, t, start, end, trigger, beat, accent, part)
    except Exception as exc:
        LOG.warning("Jaycen v5 pixel scene fallback (%s/%s): %s", variant, layout, exc)
        return None


def master_pixel_audio(
    voice_path: str | Path,
    sfx_wav_path: str | Path,
    out_wav: str | Path,
    duration: float,
    *,
    ffmpeg_bin: str,
    enable_bgm: bool = True,
) -> bool:
    """Mix narration + Jaycen sweet-september BGM (voice-ducked) + 8-bit SFX + EBU R128 loudnorm (-16 LUFS)."""
    if not (ffmpeg_bin and Path(voice_path).is_file() and SWEET_SEPTEMBER_BGM.is_file()):
        return False
    try:
        mods = _load_modules()
        AK = mods["AK"]
        AK.FFMPEG = ffmpeg_bin
        probe_cand = str(Path(ffmpeg_bin).with_name("ffprobe"))
        if Path(probe_cand).is_file():
            AK.FFPROBE = probe_cand

        work = Path(out_wav).parent
        voice_44 = work / "_jc_voice_44k.wav"
        bed_wav = work / "_jc_bed.wav"
        mix_raw = work / "_jc_mix_raw.wav"

        # Convert voice to 44.1kHz stereo 16-bit WAV matching audio_kit.SR
        subprocess.run(
            [
                ffmpeg_bin, "-y", "-v", "error", "-i", str(voice_path),
                "-ar", str(AK.SR), "-ac", "2", "-sample_fmt", "s16", str(voice_44),
            ],
            check=True,
            timeout=60,
        )

        # Build looped sweet-september BGM bed (or silence if BGM disabled)
        eff_dur = max(1.0, float(duration))
        if enable_bgm:
            AK.make_bed(
                str(SWEET_SEPTEMBER_BGM),
                eff_dur,
                str(bed_wav),
                rms_db=-32.1,
                fade_in=min(0.3, eff_dur * 0.1),
                fade_out=min(1.4, eff_dur * 0.25),
            )
        else:
            n_frames = max(1, int(round(eff_dur * AK.SR)))
            AK.write_wav(str(bed_wav), np.zeros((n_frames, 2), dtype=np.float32))

        # Read pixkit 8-bit SFX wav and fold cleanly to mono float32 at 44.1kHz
        sfx_arr = np.zeros(max(1, int(round(eff_dur * AK.SR))), dtype=np.float32)
        if Path(sfx_wav_path).is_file():
            try:
                sfx_44 = work / "_jc_sfx_44k.wav"
                subprocess.run(
                    [
                        ffmpeg_bin, "-y", "-v", "error", "-i", str(sfx_wav_path),
                        "-ar", str(AK.SR), "-ac", "1", "-sample_fmt", "s16", str(sfx_44),
                    ],
                    check=True,
                    timeout=60,
                )
                with wave.open(str(sfx_44), "rb") as wf:
                    raw = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
                n_copy = min(len(sfx_arr), len(raw))
                sfx_arr[:n_copy] = raw[:n_copy]
                sfx_44.unlink(missing_ok=True)
            except Exception:
                pass

        # Voice + voice-ducked BGM + 8-bit SFX with soft-knee limiter
        AK.mix_final(str(voice_44), str(bed_wav), sfx_arr, str(mix_raw), dur=eff_dur, sfx_gain=0.55)
        # Broadcast-grade two-pass EBU R128 loudnorm (-16 LUFS / -2 dBTP)
        AK.loudnorm_master(str(mix_raw), str(out_wav), I=-16.0, TP=-2.0)

        for tmp in (voice_44, bed_wav, mix_raw):
            tmp.unlink(missing_ok=True)
        return Path(out_wav).is_file() and Path(out_wav).stat().st_size > 1024
    except Exception as exc:
        LOG.warning("Jaycen audio mastering fallback to pixkit mix: %s", exc)
        return False
