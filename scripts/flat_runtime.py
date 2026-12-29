"""Stage and render Flat Vector Explainer videos (stagekit-texture SVG + shouzhuo-sfx + 1920x1080@30fps)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import wave

if __package__:
    from .lanshu_runtime import (
        find_tool,
        managed_runtime_base,
        safe_environment,
    )
    from .markmap_runtime import runtime_settings as markmap_runtime_settings
    from .video_schemes import render_options
else:
    from lanshu_runtime import (
        find_tool,
        managed_runtime_base,
        safe_environment,
    )
    from markmap_runtime import runtime_settings as markmap_runtime_settings
    from video_schemes import render_options

LOG = logging.getLogger(__name__)

UPSTREAM = Path(__file__).resolve().parent / "flat_upstream"
STAGEKIT_DIR = UPSTREAM / "stagekit"
ENGINE_DIR = UPSTREAM / "engine"
BGM_FILE = UPSTREAM / "bgm" / "relax_science.m4a"
SFX_RENDERER = UPSTREAM / "sfx" / "render_sfx.py"
BROWSER_LAUNCH = Path(__file__).resolve().parent / "markmap_upstream" / "scripts" / "browser_launch.mjs"

FPS = 30
VALID_STAGES = ("service_window", "night_desk", "notice_board", "lecture_hall", "money_table")
VALID_TRANS = ("cut", "dissolve", "zoom", "push")

_NUM_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:万|千|百|亿|元|块|岁|年|月|天|%|倍|折|份|种|条|步|层)?")


def runtime_ready() -> bool:
    """Return True when Flat Vector assets, shouzhuo-sfx, BGM, and Playwright+Chrome runtime are all ready."""
    required = (
        STAGEKIT_DIR / "lib.js",
        STAGEKIT_DIR / "ui.js",
        STAGEKIT_DIR / "kit.js",
        STAGEKIT_DIR / "film" / "fx.js",
        STAGEKIT_DIR / "film" / "typo.js",
        STAGEKIT_DIR / "film" / "act80.js",
        ENGINE_DIR / "flat_stages.js",
        ENGINE_DIR / "flat_player.js",
        ENGINE_DIR / "index.html",
        ENGINE_DIR / "render_flat_pipe.mjs",
        BGM_FILE,
        SFX_RENDERER,
        BROWSER_LAUNCH,
    )
    if not all(p.is_file() for p in required):
        return False
    return markmap_runtime_settings() is not None


def _clean_text(text: str, limit: int = 18) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    s = re.sub(r"[#*`>\[\]]+", "", s).strip()
    if len(s) > limit:
        return s[: limit - 1].rstrip("，。、；：,.;:") + "…"
    return s


def _extract_key_token(text: str, fallback: str = "核心要点") -> str:
    m = _NUM_RE.search(text or "")
    if m and len(m.group(0).strip()) >= 2:
        return _clean_text(m.group(0), 9)
    clauses = [c.strip() for c in re.split(r"[，。！？、；：,!?;:\n]+", text or "") if c.strip()]
    for c in clauses:
        if 3 <= len(c) <= 8:
            return c
    if clauses:
        return _clean_text(clauses[0], 8)
    return fallback


def _split_clauses(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r"[，。！？；;!?\n]+", text or "") if p.strip()]
    return parts or [str(text or "").strip()]


def _stage_closeup_cam(stage: str) -> dict[str, float]:
    if stage == "service_window":
        return {"cx": 960, "cy": 540, "k": 1.48}
    if stage == "night_desk":
        return {"cx": 980, "cy": 670, "k": 1.56}
    if stage == "notice_board":
        return {"cx": 1047, "cy": 510, "k": 1.50}
    if stage == "lecture_hall":
        return {"cx": 1320, "cy": 450, "k": 1.52}
    return {"cx": 1120, "cy": 610, "k": 1.42}


def _stage_props_from_text(stage: str, title: str, chunk_text: str, idx: int) -> dict:
    clauses = _split_clauses(chunk_text)
    c0 = clauses[0] if clauses else title
    c1 = clauses[1] if len(clauses) > 1 else c0
    c2 = clauses[2] if len(clauses) > 2 else c1
    key_tok = _extract_key_token(chunk_text, _clean_text(title, 6))

    if stage == "service_window":
        return {
            "sign": _clean_text(title, 12) or "保障办理窗口",
            "screen_top": "核 验 重 点",
            "screen_big": _clean_text(key_tok, 7),
            "screen_sub": _clean_text(c0, 11),
            "screen_wait": _clean_text(c1, 11),
            "banner": _clean_text(f"{title[:10]} · 核心要点核对", 20),
            "doc_text": _clean_text(key_tok, 5),
            "stamp": "已核验",
            "guide": "重点清单",
        }
    if stage == "night_desk":
        num_m = _NUM_RE.search(chunk_text)
        calc_num = _clean_text(num_m.group(0), 7) if num_m else f"STEP {idx + 1}"
        return {
            "calc_num": calc_num,
            "paper_title": _clean_text(title, 12),
            "paper_expr": _clean_text(c0, 16),
            "paper_result": _clean_text(key_tok if len(key_tok) >= 4 else c1, 13),
        }
    if stage == "notice_board":
        return {
            "board_title": _clean_text(title, 12),
            "ok_title": "推荐做法",
            "ok_sub": _clean_text(c0, 8),
            "no_title": "常见误区",
            "no_sub": _clean_text(c1, 8),
            "chips": [
                _clean_text(c0, 7) or "先看保障",
                _clean_text(c1, 7) or "核对条款",
                _clean_text(c2, 7) or "量力规划",
            ],
        }
    if stage == "lecture_hall":
        return {
            "banner": _clean_text(title, 12),
            "screen_title": _clean_text(c0, 13),
            "opt1": "① " + _clean_text(c1, 8),
            "opt2": "② " + _clean_text(c2, 8),
            "note": "具体以合同条款与最终承保为准",
            "podium_label": "拆 解",
        }
    return {
        "table_title": _clean_text(title, 13),
        "piles": [
            {"label": _clean_text(c0, 7) or "第一笔", "amount": _extract_key_token(c0, "基础打底"), "count": 2},
            {"label": _clean_text(c1, 7) or "第二笔", "amount": _extract_key_token(c1, "核心兜底"), "count": 4},
            {"label": _clean_text(c2, 7) or "第三笔", "amount": _extract_key_token(c2, "长期稳固"), "count": 3},
        ],
    }


def _choose_stage_for_text(text: str, group_idx: int) -> str:
    low = text or ""
    if group_idx == 0:
        return "service_window"
    if any(k in low for k in ("算", "块", "元", "万", "除以", "保费", "多少钱", "预算", "比例", "%")):
        return "night_desk" if group_idx % 2 == 1 else "money_table"
    if any(k in low for k in ("误区", "避坑", "对比", "不要", "区别", "补贴", "坑", "免责", "拒赔")):
        return "notice_board"
    if any(k in low for k in ("三步", "清单", "总结", "建议", "记住", "条款", "最后", "核对")):
        return "lecture_hall"
    return VALID_STAGES[group_idx % len(VALID_STAGES)]


def _build_badge(owner_persona: dict | None) -> dict | None:
    if not isinstance(owner_persona, dict):
        return None
    name = _clean_text(owner_persona.get("name") or "", 8)
    role = _clean_text(owner_persona.get("role") or "", 14)
    if not (name or role):
        return None
    return {"name": name or "主讲顾问", "role": role}


def build_default_flat_plan(
    title: str,
    body: str,
    captions: list[list],
    duration: float,
    owner_persona: dict | None = None,
) -> dict:
    """Build a multi-stage, wide->closeup stagekit-texture shot plan directly from narration captions."""
    dur = max(2.0, float(duration))
    norm_caps = [
        [max(0.0, float(c[0])), min(dur, float(c[1])), str(c[2]).strip()]
        for c in (captions or [])
        if len(c) >= 3 and str(c[2]).strip() and float(c[1]) > float(c[0])
    ]
    if not norm_caps:
        norm_caps = [[0.0, dur, _clean_text(body or title, 28)]]

    # Group captions into physical scene acts (~5.0-8.5s each), then split long acts into wide + closeup shots (~2.4-4.2s)
    target_groups = max(2, min(8, int(round(dur / 6.2))))
    if dur <= 8.0:
        target_groups = min(3, max(2, len(norm_caps)))
    group_dur = dur / target_groups

    shots: list[dict] = []
    actions: list[dict] = []
    shot_no = 0
    prev_stage = ""

    for g_idx in range(target_groups):
        g_from = round(g_idx * group_dur, 3)
        g_to = round(dur if g_idx == target_groups - 1 else (g_idx + 1) * group_dur, 3)
        g_span = max(1.0, g_to - g_from)
        g_caps = [c for c in norm_caps if c[1] > g_from + 0.05 and c[0] < g_to - 0.05]
        g_text = " ".join(c[2] for c in g_caps) or body or title
        stage = _choose_stage_for_text(g_text, g_idx)
        if stage == prev_stage:
            stage = VALID_STAGES[(VALID_STAGES.index(stage) + 1) % len(VALID_STAGES)]
        prev_stage = stage
        props = _stage_props_from_text(stage, title, g_text, g_idx)
        pot_wide = _extract_key_token(g_text, _clean_text(title, 7))

        if g_span >= 4.2:
            mid = round(g_from + g_span * 0.52, 3)
            # Shot A: Wide establishing physical stage
            shot_no += 1
            trans_a = "cut" if g_idx == 0 else ("push" if g_idx % 3 == 0 else "dissolve")
            shots.append({
                "from": g_from,
                "to": mid,
                "sceneAt": g_from,
                "stage": stage,
                "props": props,
                "cam": {"cx": 960, "cy": 540, "k": 1.0},
                "trans": trans_a,
                "tab": f"镜 {shot_no:02d}",
                "pot": pot_wide,
                "overlays": [
                    {
                        "kind": "huazi",
                        "text": _clean_text(pot_wide, 7),
                        "x": 760 if stage != "lecture_hall" else 560,
                        "y": 350,
                        "at": min(0.85, (mid - g_from) * 0.35),
                        "until": max(1.1, (mid - g_from) - 0.12),
                        "size": 92,
                        "rot": -4 if g_idx % 2 == 0 else 4,
                    }
                ],
            })
            if g_idx > 0:
                actions.append({
                    "t": round(max(0.05, g_from - 0.08), 3),
                    "action": "whoosh",
                    "variant": "short",
                    "direction": "ltr" if g_idx % 2 == 0 else "rtl",
                })
            # Shot B: Tight closeup on physical prop / calculation / plaque
            shot_no += 1
            pot_close = _extract_key_token(g_caps[-1][2] if g_caps else g_text, pot_wide)
            close_span = g_to - mid
            close_ovs = (
                [{"kind": "sparks", "x": 920, "y": 720, "at": 0.3, "color": "#ffcf6a"},
                 {"kind": "burst", "ch": "!", "x": 1150, "y": 530, "at": 0.4, "until": max(0.9, close_span - 0.1)}]
                if stage == "night_desk"
                else [{"kind": "ring", "x": 1000, "y": 440, "rx": 90, "ry": 58, "at": 0.25, "color": "#3d8f4f"}]
                if stage == "notice_board"
                else [{"kind": "callout", "text": _clean_text(pot_close, 6), "x": 1160, "y": 500, "toX": 890, "toY": 620,
                       "at": 0.35, "until": max(0.9, close_span - 0.1)}]
            )
            shots.append({
                "from": mid,
                "to": g_to,
                "sceneAt": g_from,
                "stage": stage,
                "props": props,
                "cam": _stage_closeup_cam(stage),
                "trans": "cut",
                "tab": f"镜 {shot_no:02d}",
                "pot": pot_close,
                "overlays": close_ovs,
            })
            actions.append({"t": round(mid + 0.12, 3), "action": "click"})
        else:
            shot_no += 1
            trans = "cut" if g_idx == 0 else ("dissolve" if g_idx % 2 == 1 else "push")
            shots.append({
                "from": g_from,
                "to": g_to,
                "sceneAt": g_from,
                "stage": stage,
                "props": props,
                "cam": {"cx": 960, "cy": 540, "k": 1.0} if g_idx % 2 == 0 else _stage_closeup_cam(stage),
                "trans": trans,
                "tab": f"镜 {shot_no:02d}",
                "pot": pot_wide,
                "overlays": [
                    {
                        "kind": "huazi" if g_idx % 2 == 0 else "burst",
                        "text": _clean_text(pot_wide, 7),
                        "ch": "!",
                        "x": 760 if g_idx % 2 == 0 else 1120,
                        "y": 360 if g_idx % 2 == 0 else 520,
                        "at": min(0.55, g_span * 0.28),
                        "until": max(0.9, g_span - 0.12),
                    }
                ],
            })
            if g_idx > 0:
                actions.append({"t": round(max(0.05, g_from), 3), "action": "whoosh", "variant": "short", "direction": "ltr"})

    return {
        "title": _clean_text(title, 20),
        "topic": _clean_text(title, 14),
        "duration": round(dur, 3),
        "badge": _build_badge(owner_persona),
        "shots": shots,
        "subtitles": norm_caps,
        "actions": actions,
        "source": "rule_flat_plan",
    }


def sanitize_flat_plan(
    raw: dict | None,
    *,
    title: str,
    body: str,
    captions: list[list],
    duration: float,
    owner_persona: dict | None = None,
) -> dict:
    """Validate and normalize an AI-directed flat plan so it renders cleanly across [0, duration]."""
    fallback = build_default_flat_plan(title, body, captions, duration, owner_persona=owner_persona)
    if not isinstance(raw, dict) or not isinstance(raw.get("shots"), list) or len(raw["shots"]) < 2:
        return fallback

    dur = max(2.0, float(duration))
    raw_shots = [s for s in raw["shots"] if isinstance(s, dict)]
    if len(raw_shots) < 2:
        return fallback

    # Normalize shot timestamps continuously across [0, dur]
    cleaned: list[dict] = []
    actions: list[dict] = []
    n = len(raw_shots)
    for i, item in enumerate(raw_shots):
        stage = str(item.get("stage") or "").strip()
        if stage not in VALID_STAGES:
            stage = VALID_STAGES[i % len(VALID_STAGES)]
        trans = str(item.get("trans") or "cut").strip().lower()
        if trans not in VALID_TRANS:
            trans = "cut"
        if i == 0:
            trans = "cut"
        t_from = round((i / n) * dur, 3) if not isinstance(item.get("from"), (int, float)) else max(0.0, float(item["from"]))
        t_to = round(((i + 1) / n) * dur, 3) if not isinstance(item.get("to"), (int, float)) else min(dur, float(item["to"]))
        if i == 0:
            t_from = 0.0
        else:
            t_from = cleaned[-1]["to"]
        if i == n - 1:
            t_to = round(dur, 3)
        elif t_to <= t_from + 0.8:
            t_to = round(min(dur, t_from + max(1.2, (dur - t_from) / max(1, n - i))), 3)
        if t_to <= t_from + 0.2:
            continue
        cam_raw = item.get("cam") if isinstance(item.get("cam"), dict) else {}
        k = max(1.0, min(2.0, float(cam_raw.get("k") or 1.0)))
        cam = {
            "cx": float(cam_raw.get("cx") or 960),
            "cy": float(cam_raw.get("cy") or 540),
            "k": k,
        }
        props_raw = item.get("props") if isinstance(item.get("props"), dict) else {}
        base_props = _stage_props_from_text(stage, title, body, i)
        props = {**base_props, **{pk: pv for pk, pv in props_raw.items() if pv is not None}}
        ovs = []
        for ov in (item.get("overlays") or [])[:2]:
            if isinstance(ov, dict) and ov.get("kind") in ("huazi", "callout", "burst", "ring", "sparks"):
                ovs.append(ov)
        scene_at = t_from
        if cleaned and cleaned[-1]["stage"] == stage and props == cleaned[-1]["props"]:
            scene_at = cleaned[-1]["sceneAt"]
        cleaned.append({
            "from": round(t_from, 3),
            "to": round(t_to, 3),
            "sceneAt": round(scene_at, 3),
            "stage": stage,
            "props": props,
            "cam": cam,
            "trans": trans,
            "tab": f"镜 {len(cleaned) + 1:02d}",
            "pot": _clean_text(item.get("pot") or _extract_key_token(title, "要点"), 9),
            "overlays": ovs,
        })
        if len(cleaned) > 1 and trans in ("push", "dissolve", "zoom"):
            actions.append({"t": round(max(0.05, t_from - 0.06), 3), "action": "whoosh", "variant": "short", "direction": "ltr"})
        elif len(cleaned) > 1:
            actions.append({"t": round(t_from + 0.1, 3), "action": "click"})

    if not cleaned:
        return fallback
    cleaned[-1]["to"] = round(dur, 3)

    return {
        "title": _clean_text(raw.get("title") or title, 20),
        "topic": _clean_text(raw.get("topic") or title, 14),
        "duration": round(dur, 3),
        "badge": _build_badge(owner_persona),
        "shots": cleaned,
        "subtitles": fallback["subtitles"],
        "actions": actions,
        "source": "ai_flat_storyboard",
    }


def _build_local_font_css(stage_dir: Path) -> str:
    """Expose local Noto Sans SC variable woff2 fonts inside stage_dir/fonts/ over HTTP for headless Linux parity."""
    base = managed_runtime_base()
    if not base:
        return ""
    nm = base / "lanshu" / "node_modules"
    noto_dir = nm / "@fontsource-variable" / "noto-sans-sc" / "files"
    if not noto_dir.is_dir():
        return ""
    fonts_link = stage_dir / "fonts"
    if not fonts_link.exists():
        try:
            fonts_link.symlink_to(noto_dir)
        except OSError:
            shutil.copytree(noto_dir, fonts_link)

    css_lines: list[str] = []
    # Load CJK subsets cleanly by matching @fontsource's own index.css unicode-range declarations when available!
    index_css = nm / "@fontsource-variable" / "noto-sans-sc" / "index.css"
    if index_css.is_file():
        raw_css = index_css.read_text(encoding="utf-8", errors="ignore")
        # Rewrite relative ./files/ URLs to ./fonts/ and alias both "Noto Sans SC Variable" and "Noto Sans SC"
        rewritten = raw_css.replace("./files/", "./fonts/")
        aliased = rewritten.replace("'Noto Sans SC Variable'", "'Noto Sans SC'").replace('"Noto Sans SC Variable"', '"Noto Sans SC"')
        return rewritten + "\n" + aliased

    for wf in sorted(noto_dir.glob("*.woff2"))[:12]:
        for fam in ("Noto Sans SC Variable", "Noto Sans SC"):
            css_lines.append(
                f'@font-face {{ font-family: "{fam}"; font-style: normal; font-weight: 100 900; '
                f'font-display: block; src: url("./fonts/{wf.name}") format("woff2"); }}'
            )
    return "\n".join(css_lines)


def _render_flat_sfx(work: Path, actions: list[dict], duration: float) -> Path | None:
    """Synthesize procedural 4-engine SFX WAV via vendored shouzhuo-sfx/render_sfx.py."""
    if not actions or not SFX_RENDERER.is_file():
        return None
    actions_path = work / "flat_actions.json"
    sfx_wav = work / "flat_sfx.wav"
    normalized = []
    for a in actions:
        if not isinstance(a, dict):
            continue
        at_sec = float(a.get("at_sec") if "at_sec" in a else a.get("t", -1))
        if not (0.0 <= at_sec <= max(0.1, duration - 0.05)):
            continue
        act_name = str(a.get("action") or "soft_click")
        entry = {"action": act_name, "at_sec": round(at_sec, 3)}
        if act_name == "whoosh":
            entry["direction"] = a.get("direction") if a.get("direction") in ("ltr", "rtl") else "ltr"
            entry["duration_sec"] = float(a.get("duration_sec") or 0.45)
        normalized.append(entry)
    if not normalized:
        return None
    payload = {
        "duration_sec": round(float(duration), 3),
        "actions": normalized,
    }
    actions_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        res = subprocess.run(
            [sys.executable, str(SFX_RENDERER), str(actions_path), "--out", str(sfx_wav)],
            cwd=SFX_RENDERER.parent,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if res.returncode == 0 and sfx_wav.is_file() and sfx_wav.stat().st_size > 1024:
            return sfx_wav
        LOG.warning("shouzhuo-sfx render_sfx skipped (rc=%s): %s", res.returncode, (res.stderr or "")[-200:])
    except Exception as exc:
        LOG.warning("shouzhuo-sfx render_sfx error: %s", exc)
    return None


def _mix_flat_audio(
    work: Path,
    voice_wav: Path,
    sfx_wav: Path | None,
    duration: float,
    out_wav: Path,
    ffmpeg_bin: str,
    *,
    enable_bgm: bool = True,
) -> Path:
    """3-track broadcast mix faithful to flat-vector-explainer Episode 68/69/78 spec (voice + ducked BGM + ducked SFX + alimiter)."""
    if not enable_bgm or not BGM_FILE.is_file():
        # Pure voice (+ optional SFX) cleanly formatted to 48k stereo
        if sfx_wav and sfx_wav.is_file():
            fc = (
                "[0:a]pan=stereo|c0=c0|c1=c0,asplit=2[v_sc][v_mix];"
                "[1:a]volume=0.6[s0];"
                "[s0][v_sc]sidechaincompress=threshold=0.03:ratio=5:attack=12:release=280[s_duck];"
                "[v_mix][s_duck]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.891:level=disabled[aout]"
            )
            subprocess.run(
                [ffmpeg_bin, "-y", "-v", "error", "-i", str(voice_wav), "-i", str(sfx_wav),
                 "-filter_complex", fc, "-map", "[aout]", "-ar", "48000", "-ac", "2", "-t", f"{duration:.3f}", str(out_wav)],
                check=True, timeout=120,
            )
            return out_wav
        subprocess.run(
            [ffmpeg_bin, "-y", "-v", "error", "-i", str(voice_wav),
             "-af", "pan=stereo|c0=c0|c1=c0,alimiter=limit=0.891:level=disabled",
             "-ar", "48000", "-ac", "2", "-t", f"{duration:.3f}", str(out_wav)],
            check=True, timeout=120,
        )
        return out_wav

    dur = max(1.0, float(duration))
    fade_in = min(1.5, dur * 0.15)
    fade_out = min(4.0, dur * 0.25)
    fade_st = max(0.0, dur - fade_out)

    # Auto loop count for 142s BGM track (crossfade 1.5s => +140.5s per segment)
    if dur <= 140.0:
        bgm_chain = f"[1:a]atrim=0:{dur + 0.3:.3f},asetpts=PTS-STARTPTS"
    elif dur <= 282.0:
        bgm_chain = (
            "[1:a]atrim=0:142,asplit=2[b1][b2];"
            "[b1][b2]acrossfade=d=1.5:c1=tri:c2=tri,"
            f"atrim=0:{dur + 0.3:.3f},asetpts=PTS-STARTPTS"
        )
    elif dur <= 422.5:
        bgm_chain = (
            "[1:a]atrim=0:142,asplit=3[b1][b2][b3];"
            "[b1][b2]acrossfade=d=1.5:c1=tri:c2=tri[b12];"
            "[b12][b3]acrossfade=d=1.5:c1=tri:c2=tri,"
            f"atrim=0:{dur + 0.3:.3f},asetpts=PTS-STARTPTS"
        )
    else:
        bgm_chain = (
            "[1:a]atrim=0:142,asplit=4[b1][b2][b3][b4];"
            "[b1][b2]acrossfade=d=1.5:c1=tri:c2=tri[b12];"
            "[b12][b3]acrossfade=d=1.5:c1=tri:c2=tri[b123];"
            "[b123][b4]acrossfade=d=1.5:c1=tri:c2=tri,"
            f"atrim=0:{dur + 0.3:.3f},asetpts=PTS-STARTPTS"
        )

    bgm_chain += f",afade=t=in:st=0:d={fade_in:.2f},afade=t=out:st={fade_st:.2f}:d={fade_out:.2f},volume=-9dB[bgm_raw];"

    if sfx_wav and sfx_wav.is_file():
        fc = (
            "[0:a]pan=stereo|c0=c0|c1=c0,asplit=3[v_bgm][v_sfx][v_mix];"
            + bgm_chain
            + "[bgm_raw][v_bgm]sidechaincompress=threshold=0.03:ratio=5:attack=20:release=420[bgm_duck];"
            + "[2:a]volume=0.6[sfx_raw];"
            + "[sfx_raw][v_sfx]sidechaincompress=threshold=0.03:ratio=5:attack=12:release=280[sfx_duck];"
            + "[v_mix][bgm_duck][sfx_duck]amix=inputs=3:normalize=0:duration=first,alimiter=limit=0.891:level=disabled[aout]"
        )
        cmd = [
            ffmpeg_bin, "-y", "-v", "error",
            "-i", str(voice_wav), "-i", str(BGM_FILE), "-i", str(sfx_wav),
            "-filter_complex", fc, "-map", "[aout]",
            "-ar", "48000", "-ac", "2", "-t", f"{dur:.3f}", str(out_wav),
        ]
    else:
        fc = (
            "[0:a]pan=stereo|c0=c0|c1=c0,asplit=2[v_bgm][v_mix];"
            + bgm_chain
            + "[bgm_raw][v_bgm]sidechaincompress=threshold=0.03:ratio=5:attack=20:release=420[bgm_duck];"
            + "[v_mix][bgm_duck]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.891:level=disabled[aout]"
        )
        cmd = [
            ffmpeg_bin, "-y", "-v", "error",
            "-i", str(voice_wav), "-i", str(BGM_FILE),
            "-filter_complex", fc, "-map", "[aout]",
            "-ar", "48000", "-ac", "2", "-t", f"{dur:.3f}", str(out_wav),
        ]

    subprocess.run(cmd, check=True, timeout=180)
    return out_wav


def _run_checked(cmd: list[str], *, cwd: Path, env: dict[str, str], timeout: int, stream_progress: bool = False) -> str:
    if not stream_progress:
        res = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
        if res.returncode != 0:
            tail = ((res.stderr or "") + "\n" + (res.stdout or "")).strip()[-800:]
            raise RuntimeError(f"命令执行失败（code={res.returncode}）: {tail}")
        return res.stdout or ""

    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
    )
    lines: list[str] = []
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            lines.append(line)
            if line.startswith("PROGRESS "):
                print(line.strip(), flush=True)
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise RuntimeError(f"平涂矢量渲染超时（>{timeout}s）")
    if rc != 0:
        raise RuntimeError(f"平涂矢量渲染失败（code={rc}）: {''.join(lines[-20:])[-800:]}")
    return "".join(lines)


def render_flat(manifest_path: Path) -> dict:
    """Render a Flat Vector Explainer video (1920x1080@30fps) from job manifest + narration.wav + captions.json."""
    settings = markmap_runtime_settings()
    if settings is None or not runtime_ready():
        raise RuntimeError("平涂矢量渲染环境未就绪，请先在管理员设置中补齐视频运行环境")
    mm_root, node_cli, browser, _mm_bin = settings
    ffmpeg_bin = find_tool("ffmpeg")
    if not ffmpeg_bin:
        raise RuntimeError("缺少 FFmpeg，无法渲染平涂矢量视频")

    work = manifest_path.parent.resolve()
    spec = json.loads(manifest_path.read_text(encoding="utf-8"))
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

    raw_plan = None
    plan_file = work / "flat_plan.json"
    if plan_file.is_file():
        try:
            raw_plan = json.loads(plan_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw_plan = None
    plan = sanitize_flat_plan(raw_plan, title=title, body=body, captions=captions, duration=duration, owner_persona=owner_persona)

    # Stage self-contained browser project
    stage = work / "_flat_stage"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True, exist_ok=True)
    shutil.copytree(STAGEKIT_DIR, stage / "stagekit")
    shutil.copytree(ENGINE_DIR, stage / "engine")
    shutil.copyfile(ENGINE_DIR / "index.html", stage / "index.html")
    shutil.copyfile(BROWSER_LAUNCH, stage / "engine" / "browser_launch.mjs")

    # Symlink Playwright node_modules from managed Markmap runtime (zero extra npm installs!)
    nm_link = stage / "node_modules"
    if not nm_link.exists():
        nm_link.symlink_to(mm_root / "node_modules")

    # Local Noto Sans SC variable fonts for identical typography on macOS & bare Linux servers
    (stage / "fonts.css").write_text(_build_local_font_css(stage), encoding="utf-8")
    (stage / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PROGRESS 12", flush=True)

    # Synthesize procedural SFX + 3-track broadcast audio mix
    sfx_wav = _render_flat_sfx(work, plan.get("actions") or [], duration)
    mix_wav = stage / "mix.wav"
    _mix_flat_audio(work, voice_wav, sfx_wav, duration, mix_wav, ffmpeg_bin, enable_bgm=enable_bgm)
    print("PROGRESS 24", flush=True)

    env = {
        **safe_environment(),
        "MARKMAP_BROWSER_PATH": str(browser),
        "MARKMAP_FFMPEG_PATH": str(ffmpeg_bin),
        "NODE_PATH": str(mm_root / "node_modules"),
    }

    total_frames = max(1, int(round(duration * FPS)))
    out_mp4 = work / "video.mp4"
    render_script = stage / "engine" / "render_flat_pipe.mjs"

    if total_frames > 1200:
        mid = total_frames // 2
        c1, c2 = stage / "chunk_0.mp4", stage / "chunk_1.mp4"
        jobs = [
            (0, mid, c1, 26, 33),
            (mid, total_frames, c2, 59, 33),
        ]

        def _run_chunk(f0: int, f1: int, target: Path, pbase: int, pspan: int) -> None:
            _run_checked(
                [
                    *node_cli, str(render_script),
                    "--dir", str(stage),
                    "--from", str(f0), "--to", str(f1),
                    "--out", str(target),
                    "--ffmpeg", str(ffmpeg_bin),
                    "--preset", "medium", "--crf", "18",
                    "--progress-base", str(pbase), "--progress-span", str(pspan),
                ],
                cwd=stage,
                env=env,
                timeout=900,
                stream_progress=(f0 == 0),
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [pool.submit(_run_chunk, *jb) for jb in jobs]
            for fut in as_completed(futs):
                fut.result()

        concat_txt = stage / "concat.txt"
        concat_txt.write_text(f"file '{c1.name}'\nfile '{c2.name}'\n", encoding="utf-8")
        video_only = stage / "video_only.mp4"
        _run_checked(
            [ffmpeg_bin, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", str(video_only)],
            cwd=stage, env=env, timeout=120,
        )
        _run_checked(
            [
                ffmpeg_bin, "-y", "-v", "error", "-i", str(video_only), "-i", str(mix_wav),
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
                "-af", "apad", "-shortest", "-movflags", "+faststart", str(out_mp4),
            ],
            cwd=stage, env=env, timeout=180,
        )
    else:
        _run_checked(
            [
                *node_cli, str(render_script),
                "--dir", str(stage),
                "--out", str(out_mp4),
                "--audio", str(mix_wav),
                "--ffmpeg", str(ffmpeg_bin),
                "--preset", "medium", "--crf", "18",
                "--progress-base", "26", "--progress-span", "68",
            ],
            cwd=stage,
            env=env,
            timeout=900,
            stream_progress=True,
        )

    print("PROGRESS 95", flush=True)
    meta = {
        "lanshu_engine": "flat_stagekit",
        "storyboard_source": plan.get("source", "rule_flat_plan"),
        "resolution": "1920x1080",
        "aspect_ratio": "16:9",
        "fps": FPS,
        "shots": len(plan.get("shots") or []),
        "sfx_enabled": bool(sfx_wav and sfx_wav.is_file()),
        "bgm_enabled": enable_bgm,
        "duration": round(duration, 3),
    }
    (work / "flat-render.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.rmtree(stage, ignore_errors=True)
    return meta
