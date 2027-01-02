"""Stage and render Markmap Explainer Videos (cards mindmap + hand-drawn annotations + 1920x1080@30fps)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import SequenceMatcher
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

if __package__:
    from .lanshu_runtime import (
        augmented_path,
        executable,
        find_tool,
        managed_runtime_base,
        node_command,
        runtime_settings as lanshu_runtime_settings,
        safe_environment,
    )
    from .video_schemes import render_options
else:
    from lanshu_runtime import (
        augmented_path,
        executable,
        find_tool,
        managed_runtime_base,
        node_command,
        runtime_settings as lanshu_runtime_settings,
        safe_environment,
    )
    from video_schemes import render_options


SOURCES = Path(__file__).resolve().parent / "markmap_upstream"
MARKMAP_CLI_VERSION = "1.2.1"
PLAYWRIGHT_VERSION = "1.59.1"
DEPENDENCY_PATHS = (
    "@markmap/cli/package.json",
    "playwright/package.json",
)
COLOR_PALETTE_11 = (
    "#3E7BD6",
    "#E17A2D",
    "#2E9E6B",
    "#D1474B",
    "#8A5AD6",
    "#B58B2E",
    "#D4579B",
    "#2D97A8",
    "#6E8F35",
    "#5C6FB8",
    "#A66A45",
)
FPS = 30
CN_NUMS = ("一", "二", "三", "四", "五", "六", "七", "八")


def runtime_root() -> Path:
    path = os.environ.get("ACQUISITION_MARKMAP_RUNTIME", "").strip()
    if path:
        return Path(path).expanduser().resolve()
    base = managed_runtime_base()
    if base and (base / "markmap" / "runtime.json").is_file():
        return (base / "markmap").resolve()
    if base:
        return (base / "markmap").resolve()
    return (Path.home() / ".local/share/acquisition-space/markmap").resolve()


def _find_markmap_bin(root: Path) -> Path | None:
    candidates = [
        root / "node_modules" / ".bin" / "markmap",
        root / "node_modules" / "@markmap" / "cli" / "dist" / "cli.js",
        root / "node_modules" / "@markmap" / "cli" / "bin" / "cli.js",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    pkg_json = root / "node_modules" / "@markmap" / "cli" / "package.json"
    if pkg_json.is_file():
        try:
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
            bin_field = pkg.get("bin")
            rel = bin_field.get("markmap") if isinstance(bin_field, dict) else bin_field
            if isinstance(rel, str) and rel.strip():
                resolved = (pkg_json.parent / rel).resolve()
                if resolved.is_file():
                    return resolved
        except (OSError, ValueError):
            pass
    return None


def _resolve_browser(metadata_browser: str | None = None) -> Path | None:
    """Resolve browser executable, preferring official Google Chrome over Chromium headless shell."""
    candidates: list[Path] = []
    # Prefer official Google Chrome first for parity with SKILL.md (macOS & Linux chrome-stable)
    for fixed in (
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        Path("/usr/bin/google-chrome-stable"),
        Path("/usr/bin/google-chrome"),
    ):
        candidates.append(fixed)
    for name in ("google-chrome-stable", "google-chrome"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    if metadata_browser:
        candidates.append(Path(metadata_browser))
    hf_settings = lanshu_runtime_settings()
    if hf_settings and hf_settings[2]:
        candidates.append(Path(hf_settings[2]))
    for fixed in (
        Path("/usr/bin/chromium"),
        Path("/usr/bin/chromium-browser"),
    ):
        candidates.append(fixed)
    for name in ("chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    for cand in candidates:
        try:
            resolved = cand.expanduser().resolve()
        except OSError:
            continue
        if executable(resolved):
            return resolved
    return None


def markmap_environment_diagnostics() -> dict:
    """Inspect Markmap browser channel, fonts, CLI, and upstream script readiness for /api/health & UI."""
    settings = runtime_settings()
    browser = settings[2] if settings else _resolve_browser()
    browser_str = str(browser) if browser else ""
    b_low = browser_str.lower()
    if "google chrome" in b_low or "google-chrome" in b_low:
        channel = "chrome"
    elif browser_str:
        channel = "chromium"
    else:
        channel = "missing"
    font_css = _build_local_font_css()
    is_mac = os.uname().sysname == "Darwin"
    has_lxgw = "LXGW WenKai" in font_css
    has_long_cang = "Long Cang" in font_css or "@fontsource/long-cang" in font_css or "long-cang" in font_css
    handwriting_font = (
        "Hannotate SC"
        if is_mac
        else ("LXGW WenKai" if has_lxgw else ("Long Cang" if has_long_cang else "Noto Sans CJK SC"))
    )
    sans_font = "PingFang SC" if is_mac else ("Noto Sans CJK SC" if font_css else "system-sans")
    tools_ok = {
        name: (SOURCES / "scripts" / name).is_file()
        for name in ("srt_to_timing.py", "measure.mjs", "build_timeline.mjs", "build_player.mjs", "preview.mjs", "shot_overview.mjs", "render_pipe.mjs", "make_mix.py")
    }
    return {
        "ready": settings is not None,
        "markmap_cli": MARKMAP_CLI_VERSION,
        "playwright": PLAYWRIGHT_VERSION,
        "browser_channel": channel,
        "browser_path": browser_str,
        "sans_font": sans_font,
        "handwriting_font": handwriting_font,
        "font_css_ready": bool(font_css) or is_mac,
        "tools": tools_ok,
        "all_tools_ready": all(tools_ok.values()),
    }


def runtime_settings():
    root = runtime_root()
    try:
        metadata = json.loads((root / "runtime.json").read_text(encoding="utf-8"))
        node = Path(metadata["node"])
        lock = (root / "package-lock.json").read_bytes()
    except (OSError, KeyError, TypeError, ValueError):
        return None
    mac_arch = metadata.get("mac_arch")
    valid_arches = ("arm64", "x86_64") if os.uname().sysname == "Darwin" else (None,)
    browser = _resolve_browser(metadata.get("browser"))
    markmap_bin = _find_markmap_bin(root)
    if (
        metadata.get("markmap_cli") != MARKMAP_CLI_VERSION
        or lock != (SOURCES / "package-lock.json").read_bytes()
        or mac_arch not in valid_arches
        or not executable(node)
        or browser is None
        or markmap_bin is None
        or not (root / "node_modules" / ".bin" / "markmap").exists()
        or not all((root / "node_modules" / rel).is_file() for rel in DEPENDENCY_PATHS)
        or not all(find_tool(name) for name in ("ffmpeg", "ffprobe"))
        or not (SOURCES / "scripts" / "render_pipe.mjs").is_file()
    ):
        return None
    return root, node_command(node, mac_arch), browser, markmap_bin


def runtime_ready() -> bool:
    return runtime_settings() is not None


def _build_local_font_css() -> str:
    """Build @font-face CSS pointing to locally installed CJK & handwriting web fonts (ensures Linux parity)."""
    blocks: list[str] = []
    search_roots: list[Path] = []
    hf_settings = lanshu_runtime_settings()
    if hf_settings:
        search_roots.append(hf_settings[0] / "node_modules")
    base = managed_runtime_base()
    if base:
        search_roots.append(base / "lanshu" / "node_modules")
        if (base / "fonts").is_dir():
            sans_added = False
            hw_added = False
            for font_file in sorted((base / "fonts").glob("*.otf")) + sorted((base / "fonts").glob("*.ttf")):
                uri = font_file.resolve().as_uri()
                fmt = "opentype" if font_file.suffix.lower() == ".otf" else "truetype"
                fname_low = font_file.name.lower()
                if not hw_added and any(tok in fname_low for tok in ("wenkai", "lxgw", "kaiti", "longcang", "hand")):
                    blocks.append(
                        f'@font-face {{ font-family: "LXGW WenKai"; font-style: normal; font-weight: 400 700; '
                        f'src: url("{uri}") format("{fmt}"); }}'
                    )
                    hw_added = True
                elif not sans_added:
                    blocks.append(
                        f'@font-face {{ font-family: "Noto Sans CJK SC"; font-style: normal; font-weight: 400 700; '
                        f'src: url("{uri}") format("{fmt}"); }}'
                    )
                    sans_added = True

    def _inline_fontsource_css(pkg_rel: str) -> str:
        for nm in search_roots:
            css_path = nm / pkg_rel / "index.css"
            if not css_path.is_file():
                continue
            raw = css_path.read_text(encoding="utf-8", errors="ignore")
            base_dir = css_path.parent

            def repl(match: re.Match[str]) -> str:
                rel_url = match.group(1).strip().strip("\"'")
                if rel_url.startswith(("http://", "https://", "data:", "file://")):
                    return match.group(0)
                target = (base_dir / rel_url).resolve()
                if target.is_file():
                    return f'url("{target.as_uri()}")'
                return match.group(0)

            return re.sub(r'url\(([^)]+)\)', repl, raw)
        return ""

    for pkg_name in (
        "@fontsource-variable/noto-sans-sc",
        "@fontsource/long-cang",
        "@fontsource/zcool-xiaowei",
    ):
        css_text = _inline_fontsource_css(pkg_name)
        if css_text:
            blocks.append(css_text)

    if blocks:
        blocks.append(
            'svg, text, tspan { font-family: "PingFang SC", "Hiragino Sans GB", "Noto Sans SC Variable", "Noto Sans CJK SC", "Microsoft YaHei", sans-serif; }'
        )
    return "\n".join(blocks)


def _strip_inline_markdown(text: str) -> str:
    s = str(text or "")
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"[*_`~]+", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def sanitize_outline_md(raw_md: str, fallback_title: str = "核心知识点拆解") -> str:
    """Normalize an outline into valid frontmatter + clean plain-text headings/bullets so measure.mjs gets 0 TEXT DIFF."""
    text = str(raw_md or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*|\s*```$", "", text).strip()

    # Strip existing frontmatter if present; we always emit the canonical calibrated cards frontmatter.
    body_lines: list[str] = []
    lines = text.splitlines()
    idx = 0
    if lines and lines[0].strip() == "---":
        idx = 1
        while idx < len(lines) and lines[idx].strip() != "---":
            idx += 1
        if idx < len(lines) and lines[idx].strip() == "---":
            idx += 1
    body_lines = lines[idx:]

    cleaned: list[tuple[str, str]] = []  # (prefix, clean_text)
    has_root = False
    for raw in body_lines:
        if not raw.strip():
            continue
        m_h = re.match(r"^(#{1,4})\s+(.*)$", raw.strip())
        if m_h:
            hashes, content = m_h.group(1), _strip_inline_markdown(m_h.group(2))
            if not content:
                continue
            if len(hashes) == 1:
                if has_root:
                    hashes = "##"
                else:
                    has_root = True
            cleaned.append((hashes + " ", content[:28]))
            continue
        m_b = re.match(r"^(\s*)[-*•+]\s+(.*)$", raw)
        if m_b:
            indent = "  " if len(m_b.group(1).replace("\t", "  ")) >= 2 else ""
            content = _strip_inline_markdown(m_b.group(2))
            if not content:
                continue
            cleaned.append((indent + "- ", content[:24]))

    if not has_root:
        root_title = _strip_inline_markdown(fallback_title)[:22] or "核心要点拆解"
        cleaned.insert(0, ("# ", root_title))

    # Guarantee at least 1 chapter heading under root so markmap builds a rich multi-branch tree
    has_h2 = any(p == "## " for p, _ in cleaned)
    if not has_h2 and len(cleaned) >= 2:
        cleaned.insert(1, ("## ", "核心拆解"))

    node_count = len(cleaned)
    use_two_sided = node_count >= 18
    color_yaml = "\n".join(f'    - "{c}"' for c in COLOR_PALETTE_11)
    fm = (
        "---\n"
        "markmap:\n"
        "  theme: cards\n"
        + ("  layout: two-sided\n" if use_two_sided else "")
        + "  levelGap: 64\n"
        "  siblingGap: 4\n"
        "  wrapWidth: 260\n"
        "  colorDepth: 2\n"
        "  color:\n"
        f"{color_yaml}\n"
        "---\n\n"
    )
    out_lines: list[str] = []
    for prefix, content in cleaned:
        if prefix in ("# ", "## ") and out_lines:
            out_lines.append("")
        out_lines.append(f"{prefix}{content}")
    return fm + "\n".join(out_lines) + "\n"


def _compact_phrase(text: str, max_len: int = 16) -> str:
    s = _strip_inline_markdown(text)
    s = re.sub(r"^[，,。！？!?;；：:\-\s]+|[，,。！？!?;；：:\s]+$", "", s)
    if len(s) <= max_len:
        return s
    # Prefer cutting at an inner clause separator if available
    for sep in ("：", ":", "，", ",", "、", "；", " "):
        pos = s.find(sep)
        if 4 <= pos <= max_len:
            return s[:pos].strip()
    return s[:max_len].strip()


def build_default_outline(title: str, body: str, captions: list) -> str:
    """Deterministic fallback outline builder when LLM Director is unavailable."""
    root = _compact_phrase(title or "核心知识讲解", 20) or "核心知识讲解"
    # Extract clean sentences from body (or captions fallback)
    raw_text = str(body or "").strip()
    if not raw_text and captions:
        raw_text = "。".join(str(c[2]) for c in captions if isinstance(c, (list, tuple)) and len(c) >= 3)
    sentences = [
        _strip_inline_markdown(seg)
        for seg in re.split(r"[。！？!?\n]+", raw_text)
        if _strip_inline_markdown(seg)
    ]
    if not sentences:
        sentences = [root, "理清核心逻辑", "看清关键差异", "做好落地行动"]

    # Group sentences into 3-6 balanced chapters with sub-clauses as leaf cards
    n_sent = len(sentences)
    n_chapters = max(2, min(6, (n_sent + 2) // 3 if n_sent >= 6 else min(4, n_sent)))
    chunk_size = max(1, math.ceil(n_sent / n_chapters))

    md_lines = [f"# {root}"]
    for ch_idx in range(n_chapters):
        chunk = sentences[ch_idx * chunk_size : (ch_idx + 1) * chunk_size]
        if not chunk:
            continue
        cn_label = CN_NUMS[ch_idx] if ch_idx < len(CN_NUMS) else str(ch_idx + 1)
        ch_head = _compact_phrase(chunk[0], 11)
        md_lines.append(f"## {cn_label}、{ch_head}")
        for sent in chunk:
            clauses = [
                _compact_phrase(cl, 16)
                for cl in re.split(r"[，,；;：:、]+", sent)
                if len(_compact_phrase(cl, 16)) >= 2
            ]
            if len(clauses) >= 3:
                md_lines.append(f"### {_compact_phrase(clauses[0], 12)}")
                for leaf in clauses[1:5]:
                    md_lines.append(f"- {leaf}")
            elif clauses:
                for leaf in clauses[:4]:
                    md_lines.append(f"- {leaf}")
            else:
                md_lines.append(f"- {_compact_phrase(sent, 16)}")
    return sanitize_outline_md("\n".join(md_lines), fallback_title=root)


def _find_cached_whisper_model() -> Path | None:
    cache_dirs: list[Path] = []
    if os.environ.get("HF_HOME"):
        cache_dirs.append(Path(os.environ["HF_HOME"]).expanduser() / "hub")
    base = managed_runtime_base()
    if base:
        cache_dirs.append(base / "hf-cache" / "hub")
    cache_dirs.append(Path.home() / ".cache/huggingface/hub")
    for cache in cache_dirs:
        if not cache.is_dir():
            continue
        for size in ("small", "base", "medium"):
            for p in sorted(cache.glob(f"models--Systran--faster-whisper-{size}/snapshots/*")):
                if (p / "model.bin").is_file() and (p / "config.json").is_file():
                    return p
    return None


def _offline_whisper_words(
    narration_wav: Path,
    audio_dur: float,
    *,
    work_dir: Path | None = None,
    initial_prompt: str = "",
) -> list[list] | None:
    """Run local faster-whisper (numpy PCM via transcribe.py) with work-dir caching."""
    cache_file = (work_dir / "whisper_words.json") if work_dir is not None else None
    if cache_file is not None and cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cached, list) and cached:
                return cached
        except (OSError, ValueError):
            pass
    if importlib.util.find_spec("faster_whisper") is None:
        return None
    transcribe = Path(__file__).resolve().parent / "transcribe.py"
    if not transcribe.is_file():
        return None
    model = _find_cached_whisper_model()
    if model is None:
        return None
    try:
        # beam_size=1 runs ~4x faster on 3-5 min audio while keeping <0.1s word timestamp accuracy
        beam = "1" if audio_dur >= 45.0 else "2"
        with TemporaryDirectory(prefix="markmap-whisper-", dir=str(work_dir or narration_wav.parent)) as temp:
            cmd = [
                sys.executable, str(transcribe), str(narration_wav), temp,
                "--model", str(model), "--beam-size", beam,
            ]
            if initial_prompt:
                cmd.extend(["--prompt", initial_prompt[:220]])
            subprocess.run(
                cmd,
                env={**os.environ, "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"},
                check=True,
                capture_output=True,
                timeout=max(180, min(420, int(audio_dur * 3.5))),
            )
            words = json.loads((Path(temp) / "words.json").read_text(encoding="utf-8"))
        if isinstance(words, list) and words:
            if cache_file is not None:
                try:
                    cache_file.write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
                except OSError:
                    pass
            return words
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


# IMPORTANT: Never pass the opening sentences of the script as Whisper `initial_prompt`!
# Whisper treats `initial_prompt` as preceding text already spoken before t=0 and suppresses
# transcribing the opening 10–35 seconds of the audio (causing ~15% match rate on ~40s clips).
_WHISPER_SIMPLIFIED_ZH_HINT = "以下是简体中文普通话知识讲解录音，请完整逐字转写。"

_TRAD_TO_SIMP_TABLE = str.maketrans(
    "醫療險條藥續買萬錢這為會學專規劃養老歲繳費賬戶給與對說點網個們時後無應進過還從讓開關區發實體檢門診報銷賠額單據護長間題標寫記畫圖線範圍產種價總計算經紀問答請關註體現際確證銀國機構業號項結節靶向惡性腫瘤術院復雜難題預留餘額",
    "医疗险条药续买万钱这为会学专规划养老岁缴费账户给与对说点网个们时后无应进过还从让开关区发实体检门诊报销赔额单据护长间题标写记画图线范围产种价总计算经纪问答请关注体现际确证银国机构业号项结节靶向恶性肿瘤术院复杂难题预留余额",
)
_DIGIT_TO_ZH_TABLE = str.maketrans("0123456789", "零一二三四五六七八九")


def _normalize_zh_align_chars(text: str) -> list[str]:
    """Normalize Simplified/Traditional Chinese & Arabic/Chinese numerals for robust Whisper alignment."""
    s = str(text or "").translate(_TRAD_TO_SIMP_TABLE)

    def _num_to_zh(m: re.Match[str]) -> str:
        raw = m.group(0)
        if len(raw) == 2:
            tens, ones = int(raw[0]), int(raw[1])
            d = "零一二三四五六七八九"
            if tens == 1:
                return "十" if ones == 0 else f"十{d[ones]}"
            return f"{d[tens]}十" if ones == 0 else f"{d[tens]}十{d[ones]}"
        return raw.translate(_DIGIT_TO_ZH_TABLE)

    s = re.sub(r"\d+", _num_to_zh, s)
    s = s.replace("两", "二").replace("俩", "二")
    return [ch.lower() for ch in s if ch.isalnum()]


def align_cues_with_whisper_words_detailed(
    cues: list[dict],
    whisper_words: list[list],
    audio_dur: float,
) -> tuple[list[dict], bool, float]:
    """Force-align ground-truth script cues to real spoken Whisper word timestamps.

    Returns `(aligned_cues, ok, match_ratio)` where `match_ratio` is in [0.0, 1.0].
    """
    if not cues or not whisper_words or audio_dur <= 0.3:
        return cues, False, 0.0

    def _norm_chars(text: str) -> list[str]:
        return _normalize_zh_align_chars(text)

    heard_chars: list[str] = []
    heard_starts: list[float] = []
    heard_ends: list[float] = []
    for item in whisper_words:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            continue
        try:
            ws = max(0.0, min(audio_dur, float(item[0])))
            we = max(ws, min(audio_dur, float(item[1])))
        except (TypeError, ValueError):
            continue
        chs = _norm_chars(str(item[2]))
        if not chs:
            continue
        span = max(0.02, we - ws)
        for i_c, ch in enumerate(chs):
            cs = ws + span * (i_c / len(chs))
            ce = ws + span * ((i_c + 1) / len(chs))
            heard_chars.append(ch)
            heard_starts.append(cs)
            heard_ends.append(ce)

    if len(heard_chars) < 6:
        return cues, False, 0.0

    script_chars: list[str] = []
    cue_spans: list[tuple[int, int]] = []
    for cue in cues:
        a = len(script_chars)
        script_chars.extend(_norm_chars(cue.get("text", "")))
        b = len(script_chars)
        cue_spans.append((a, b))

    n_script = len(script_chars)
    if n_script < 6:
        return cues, False, 0.0

    matcher = SequenceMatcher(None, script_chars, heard_chars, autojunk=False)
    anchors_s: list[int] = []
    anchors_ts: list[float] = []
    anchors_te: list[float] = []
    matched = 0
    for block in matcher.get_matching_blocks():
        if block.size <= 0:
            continue
        for k in range(block.size):
            si = block.a + k
            hi = block.b + k
            anchors_s.append(si)
            anchors_ts.append(heard_starts[hi])
            anchors_te.append(heard_ends[hi])
            matched += 1

    ratio = round(matched / max(1, n_script), 3)
    if matched < min(10, n_script // 2) or ratio < 0.32:
        return cues, False, ratio

    # Interpolate start/end timestamps for every script character monotonically
    char_start = [0.0] * n_script
    char_end = [0.0] * n_script
    first_t = max(0.0, heard_starts[0])
    last_t = min(audio_dur, max(heard_ends[-1], first_t + 0.1))

    # Build boundary anchors including virtual start (0) and end (n_script-1)
    pts_idx = list(anchors_s)
    pts_ts = list(anchors_ts)
    pts_te = list(anchors_te)
    if pts_idx[0] > 0:
        pts_idx.insert(0, 0)
        pts_ts.insert(0, min(first_t, pts_ts[0]))
        pts_te.insert(0, min(first_t + 0.05, pts_te[0]))
    if pts_idx[-1] < n_script - 1:
        pts_idx.append(n_script - 1)
        pts_ts.append(max(pts_ts[-1], last_t - 0.05))
        pts_te.append(max(pts_te[-1], last_t))

    seg_p = 0
    for si in range(n_script):
        while seg_p + 1 < len(pts_idx) and pts_idx[seg_p + 1] < si:
            seg_p += 1
        i0 = pts_idx[seg_p]
        if si == i0 or seg_p + 1 >= len(pts_idx):
            ts = pts_ts[seg_p]
            te = pts_te[seg_p]
        else:
            i1 = pts_idx[seg_p + 1]
            frac = (si - i0) / max(1, i1 - i0)
            ts = pts_ts[seg_p] + frac * (pts_ts[seg_p + 1] - pts_ts[seg_p])
            te = pts_te[seg_p] + frac * (pts_te[seg_p + 1] - pts_te[seg_p])
        char_start[si] = max(0.0, min(audio_dur, ts))
        char_end[si] = max(char_start[si], min(audio_dur, te))

    aligned: list[dict] = []
    prev_end = 0.0
    for idx, (cue, (a, b)) in enumerate(zip(cues, cue_spans)):
        if b > a:
            st = char_start[a]
            ed = char_end[b - 1]
        else:
            st = prev_end
            ed = min(audio_dur, prev_end + max(0.15, float(cue.get("end", 0.2)) - float(cue.get("start", 0.0))))
        st = max(prev_end, min(audio_dur - 0.08, st))
        ed = max(st + 0.10, min(audio_dur, ed))
        if idx == len(cues) - 1:
            ed = max(ed, min(audio_dur, last_t))
        aligned.append({"start": round(st, 3), "end": round(ed, 3), "text": cue["text"]})
        prev_end = ed
    return aligned, True, ratio


def align_cues_with_whisper_words(
    cues: list[dict],
    whisper_words: list[list],
    audio_dur: float,
) -> tuple[list[dict], bool]:
    """Force-align ground-truth script cues to real spoken Whisper word timestamps via exact-char anchor interpolation."""
    aligned, ok, _ratio = align_cues_with_whisper_words_detailed(cues, whisper_words, audio_dur)
    return aligned, ok


def _split_long_clause_text(text: str, max_chars: int = 18) -> list[str]:
    """Split a long spoken clause into crisp single-line Markmap subtitle chunks (<= max_chars)."""
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if not clean or len(clean) <= max_chars:
        return [clean] if clean else []
    # First split at natural sentence / inner punctuation
    parts = [p.strip() for p in re.split(r"(?<=[，,；;。！？!?：:])", clean) if p.strip()]
    out: list[str] = []
    for part in parts:
        if len(part) <= max_chars:
            # Merge tiny trailing fragments (< 4 chars) into previous chunk if it stays <= max_chars
            if out and len(part) <= 4 and len(out[-1]) + len(part) <= max_chars:
                out[-1] += part
            else:
                out.append(part)
            continue
        # Further split at enumeration comma `、` or space if still > max_chars
        sub_parts = [sp.strip() for sp in re.split(r"(?<=[、\s])", part) if sp.strip()]
        buf = ""
        for sp in sub_parts:
            if not buf:
                buf = sp
            elif len(buf) + len(sp) <= max_chars:
                buf += sp
            else:
                out.append(buf.strip())
                buf = sp
        if buf:
            # Final hard balanced split only if a single unbroken run still exceeds max_chars
            rem = buf.strip()
            while len(rem) > max_chars:
                mid = max(6, min(max_chars, (len(rem) + 1) // 2))
                # Never cut inside an ASCII number/unit token like '3086.5元' or '120%'
                while mid < len(rem) and mid > 5 and re.match(r"[0-9A-Za-z.%万亿元岁年天倍]", rem[mid]):
                    mid -= 1
                if mid <= 4:
                    mid = max_chars
                out.append(rem[:mid].strip())
                rem = rem[mid:].strip()
            if rem:
                out.append(rem)
    return [c for c in out if c]


def draft_text_to_clauses(body: str, max_chars: int = 18) -> list[str]:
    """Turn an approved draft script body into ordered crisp single-line subtitle clauses (<= max_chars)."""
    raw = str(body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return []
    clauses: list[str] = []
    for para in re.split(r"\n+", raw):
        line = _strip_inline_markdown(para)
        if not line:
            continue
        for sent in re.split(r"(?<=[。！？!?])", line):
            s = sent.strip()
            if not s:
                continue
            clauses.extend(_split_long_clause_text(s, max_chars=max_chars))
    return clauses


def _format_srt_ts(seconds: float) -> str:
    ms = max(0, int(round(float(seconds) * 1000)))
    h = ms // 3600000
    ms %= 3600000
    m = ms // 60000
    ms %= 60000
    s = ms // 1000
    ms %= 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt_from_timing(timing: dict, out_path: Path) -> Path:
    """Export standard UTF-8 SRT file from timing.json clauses."""
    blocks: list[str] = []
    idx = 1
    for sent in timing.get("sentences") or []:
        for cl in sent.get("clauses") or []:
            txt = str(cl.get("text") or "").strip()
            if not txt:
                continue
            st = float(cl.get("start") or 0.0)
            ed = max(st + 0.08, float(cl.get("end") or (st + 0.5)))
            blocks.append(f"{idx}\n{_format_srt_ts(st)} --> {_format_srt_ts(ed)}\n{txt}\n")
            idx += 1
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(blocks), encoding="utf-8")
    return out_path


def _split_cues_single_line(cues: list[dict], max_chars: int = 18) -> list[dict]:
    """Split overly long cues proportionally into single-line <= max_chars chunks."""
    refined: list[dict] = []
    for cue in cues:
        txt = str(cue.get("text") or "").strip()
        if not txt:
            continue
        parts = _split_long_clause_text(txt, max_chars=max_chars)
        if len(parts) <= 1:
            refined.append({
                "start": round(float(cue["start"]), 3),
                "end": round(max(float(cue["start"]) + 0.08, float(cue["end"])), 3),
                "text": parts[0] if parts else txt,
            })
            continue
        total_chars = sum(len(p) for p in parts) or 1
        st0 = float(cue["start"])
        ed0 = max(st0 + 0.2, float(cue["end"]))
        span = ed0 - st0
        cur_t = st0
        for idx, part in enumerate(parts):
            dur_p = span * (len(part) / total_chars)
            nxt_t = ed0 if idx == len(parts) - 1 else round(cur_t + dur_p, 3)
            refined.append({
                "start": round(cur_t, 3),
                "end": max(round(cur_t + 0.08, 3), nxt_t),
                "text": part,
            })
            cur_t = nxt_t
    return refined


def refine_srt_cues_with_draft(
    cues: list[dict],
    draft_body: str,
    *,
    max_chars: int = 18,
) -> tuple[list[dict], bool]:
    """Use the approved draft copy as ground-truth text reference while keeping 100% exact SRT timestamps.

    If the draft clauses match the SRT text well (similarity >= 0.45), projects clean draft wording/numbers
    onto exact SRT time ranges so ASR typos in the SRT are corrected without shifting voice timing.
    """
    if not cues:
        return cues, False
    draft_clauses = draft_text_to_clauses(draft_body, max_chars=max_chars)
    if not draft_clauses:
        return _split_cues_single_line(cues, max_chars=max_chars), False

    srt_joined = "".join(re.findall(r"[\w\u4e00-\u9fff]+", "".join(c["text"] for c in cues)))
    draft_joined = "".join(re.findall(r"[\w\u4e00-\u9fff]+", "".join(draft_clauses)))
    if not srt_joined or not draft_joined:
        return _split_cues_single_line(cues, max_chars=max_chars), False

    # Build character-level timestamp curve from the exact SRT cues
    srt_chars: list[str] = []
    srt_ts: list[float] = []
    srt_te: list[float] = []
    for c in cues:
        chs = [ch.lower() for ch in str(c.get("text") or "") if ch.isalnum()]
        if not chs:
            continue
        st = float(c["start"])
        ed = max(st + 0.06, float(c["end"]))
        span = ed - st
        for i_c, ch in enumerate(chs):
            srt_chars.append(ch)
            srt_ts.append(st + span * (i_c / len(chs)))
            srt_te.append(st + span * ((i_c + 1) / len(chs)))

    if len(srt_chars) < 6:
        return _split_cues_single_line(cues, max_chars=max_chars), False

    # Convert SRT cues into pseudo whisper_words so align_cues_with_whisper_words_detailed projects draft clauses cleanly
    audio_dur = max(float(c["end"]) for c in cues)
    pseudo_words = [[srt_ts[i], srt_te[i], srt_chars[i]] for i in range(len(srt_chars))]
    draft_cue_objs = [{"start": 0.0, "end": audio_dur, "text": txt} for txt in draft_clauses]
    aligned, ok, ratio = align_cues_with_whisper_words_detailed(draft_cue_objs, pseudo_words, audio_dur)
    if ok and ratio >= 0.45:
        return aligned, True
    return _split_cues_single_line(cues, max_chars=max_chars), False


def ingest_custom_audio_and_srt(
    audio_path: Path,
    *,
    srt_path: Path | None,
    draft_body: str,
    use_draft_script: bool,
    work_dir: Path,
    use_whisper: bool | None = None,
) -> tuple[Path, list[list], dict]:
    """Ingest user-recorded MP3/WAV/M4A (+ optional SRT) with approved draft copy prioritized as ground-truth.

    - With SRT: executes official `scripts/markmap_upstream/scripts/srt_to_timing.py`, then optionally refines
      wording & <=18-char single-line split using `draft_body` while preserving exact SRT timestamps.
    - Without SRT: converts uploaded audio to 48k mono `narration.wav`, splits `draft_body` into <=18-char
      clauses, and runs offline Whisper forced alignment against the uploaded recording.
    """
    work_dir = Path(work_dir).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    audio_path = Path(audio_path).resolve()
    if not audio_path.is_file():
        raise RuntimeError("上传的真人配音文件不存在")
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("缺少 FFmpeg，无法处理上传的真人配音")

    out_wav = work_dir / "narration.wav"
    meta: dict = {
        "custom_audio": True,
        "has_custom_srt": bool(srt_path and Path(srt_path).is_file()),
        "use_draft_script": bool(use_draft_script),
        "draft_refined": False,
        "alignment_match_ratio": None,
        "timing_source": "custom_audio",
    }

    if srt_path and Path(srt_path).is_file():
        srt_path = Path(srt_path).resolve()
        # Run official upstream srt_to_timing.py inside an isolated staging directory
        with TemporaryDirectory(prefix="markmap-srt-", dir=str(work_dir)) as tmp_dir:
            tmp_root = Path(tmp_dir)
            tmp_tools = tmp_root / "tools"
            tmp_tools.mkdir(parents=True, exist_ok=True)
            shutil.copy2(SOURCES / "scripts" / "srt_to_timing.py", tmp_tools / "srt_to_timing.py")
            res = subprocess.run(
                [sys.executable, str(tmp_tools / "srt_to_timing.py"), str(srt_path), str(audio_path), "--voice", "真人配音"],
                cwd=tmp_tools,
                env=safe_environment(),
                capture_output=True,
                text=True,
                timeout=120,
            )
            if res.returncode != 0:
                raise RuntimeError(f"SRT 与配音解析失败：{(res.stderr or res.stdout).strip()[-400:]}")
            demo_wav = tmp_root / "assets" / "audio" / "demo_tts.wav"
            timing_json = tmp_root / "video" / "timing.json"
            if not demo_wav.is_file() or not timing_json.is_file():
                raise RuntimeError("srt_to_timing.py 未生成有效的音频或时间轴文件")
            shutil.copy2(demo_wav, out_wav)
            raw_timing = json.loads(timing_json.read_text(encoding="utf-8"))

        raw_cues: list[dict] = []
        for sent in raw_timing.get("sentences") or []:
            for cl in sent.get("clauses") or []:
                txt = str(cl.get("text") or "").strip()
                if txt:
                    raw_cues.append({
                        "start": float(cl.get("start") or 0.0),
                        "end": float(cl.get("end") or 0.1),
                        "text": txt,
                    })
        if not raw_cues:
            raise RuntimeError("上传的 SRT 中未解析到有效字幕条目")

        if use_draft_script and draft_body.strip():
            final_cues, refined = refine_srt_cues_with_draft(raw_cues, draft_body, max_chars=18)
            meta["draft_refined"] = refined
            meta["timing_source"] = "custom_srt_draft_refined" if refined else "custom_srt"
        else:
            final_cues = _split_cues_single_line(raw_cues, max_chars=18)
            meta["timing_source"] = "custom_srt"
        meta["alignment_match_ratio"] = 1.0
    else:
        # MP3/WAV only — convert to 48k mono WAV and align approved draft clauses via offline Whisper!
        conv = subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error", "-i", str(audio_path),
                "-vn", "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(out_wav),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if conv.returncode != 0 or not out_wav.is_file():
            raise RuntimeError(f"上传音频转码失败：{(conv.stderr or conv.stdout).strip()[-400:]}")
        with wave.open(str(out_wav), "rb") as wf:
            audio_dur = wf.getnframes() / float(wf.getframerate() or 48000)
        if audio_dur <= 0.4:
            raise RuntimeError("上传的配音音频过短或无效，请确认音频包含清晰人声")

        draft_clauses = draft_text_to_clauses(draft_body, max_chars=18) if use_draft_script else []
        should_align = (
            use_whisper
            if use_whisper is not None
            else (not os.environ.get("PYTEST_CURRENT_TEST"))
        )
        whisper_words = (
            _offline_whisper_words(
                out_wav,
                audio_dur,
                work_dir=work_dir,
                initial_prompt=_WHISPER_SIMPLIFIED_ZH_HINT,
            )
            if should_align
            else None
        )
        if draft_clauses:
            total_chars = sum(len(c) for c in draft_clauses) or 1
            cur_t = 0.0
            base_cues: list[dict] = []
            for idx, txt in enumerate(draft_clauses):
                span = audio_dur * (len(txt) / total_chars)
                nxt = audio_dur if idx == len(draft_clauses) - 1 else round(cur_t + span, 3)
                base_cues.append({"start": round(cur_t, 3), "end": max(round(cur_t + 0.08, 3), nxt), "text": txt})
                cur_t = nxt
            if whisper_words:
                aligned, ok, ratio = align_cues_with_whisper_words_detailed(base_cues, whisper_words, audio_dur)
                meta["alignment_match_ratio"] = ratio
                if ok:
                    final_cues = aligned
                    meta["draft_refined"] = True
                    meta["timing_source"] = "custom_audio_whisper_draft_aligned"
                else:
                    final_cues = base_cues
                    meta["timing_source"] = "custom_audio_draft_proportional"
                    meta["alignment_warning"] = f"自录音频与当前稿件文本匹配度偏低（{int(ratio * 100)}%），已按稿件比例分配字幕；若录音改动较大建议一并上传 SRT"
            else:
                final_cues = base_cues
                meta["timing_source"] = "custom_audio_draft_proportional"
        elif whisper_words:
            # Pure ad-lib audio with no draft text & no SRT -> group whisper words into <=18 char clauses
            grouped: list[dict] = []
            buf_txt, buf_st, buf_ed = "", 0.0, 0.0
            for item in whisper_words:
                if not isinstance(item, (list, tuple)) or len(item) < 3:
                    continue
                ws, we, wt = float(item[0]), float(item[1]), str(item[2] or "").strip()
                if not wt:
                    continue
                if not buf_txt:
                    buf_txt, buf_st, buf_ed = wt, ws, we
                elif (len(buf_txt) + len(wt) <= 16) and (ws - buf_ed < 0.45) and buf_txt[-1] not in "。！？!?":
                    buf_txt += wt
                    buf_ed = we
                else:
                    grouped.append({"start": round(buf_st, 3), "end": round(max(buf_st + 0.1, buf_ed), 3), "text": buf_txt})
                    buf_txt, buf_st, buf_ed = wt, ws, we
            if buf_txt:
                grouped.append({"start": round(buf_st, 3), "end": round(max(buf_st + 0.1, buf_ed), 3), "text": buf_txt})
            final_cues = _split_cues_single_line(grouped, max_chars=18)
            meta["timing_source"] = "custom_audio_whisper_asr"
            meta["alignment_match_ratio"] = 1.0
        else:
            raise RuntimeError("未上传 SRT 且本机 Whisper 暂不可用，请同时上传配套 .srt 字幕文件或勾选使用当前稿件")

    captions = [[round(c["start"], 3), round(c["end"], 3), c["text"]] for c in final_cues]
    (work_dir / "captions.json").write_text(json.dumps(captions, ensure_ascii=False, indent=1), encoding="utf-8")
    # Build SRT file immediately for user download / archive
    srt_timing = {"sentences": [{"clauses": final_cues}]}
    write_srt_from_timing(srt_timing, work_dir / "narration.srt")
    (work_dir / "custom_audio_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_wav, captions, meta


def captions_to_timing(
    captions: list,
    narration_wav: Path,
    video_dir: Path,
    audio_dir: Path,
    *,
    work_dir: Path | None = None,
    use_whisper: bool | None = None,
) -> dict:
    """Convert narration.wav + captions.json into 48k mono demo_tts.wav, script.json & Whisper-aligned timing.json."""
    video_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)
    out_wav = audio_dir / "demo_tts.wav"

    ffmpeg = find_tool("ffmpeg")
    if ffmpeg:
        subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error", "-i", str(narration_wav),
                "-vn", "-ac", "1", "-ar", "48000", "-c:a", "pcm_s16le", str(out_wav),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
    else:
        import av
        import numpy as np
        resampler = av.AudioResampler(format="s16", layout="mono", rate=48000)
        chunks = []
        with av.open(str(narration_wav)) as container:
            astream = container.streams.audio[0]
            for frame in container.decode(astream):
                for rf in resampler.resample(frame):
                    chunks.append(rf.to_ndarray().tobytes())
            for rf in resampler.resample(None):
                chunks.append(rf.to_ndarray().tobytes())
        pcm = np.frombuffer(b"".join(chunks), dtype=np.int16)
        with wave.open(str(out_wav), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(48000)
            wf.writeframes(pcm.tobytes())

    with wave.open(str(out_wav), "rb") as wf:
        audio_dur = wf.getnframes() / float(wf.getframerate() or 48000)

    cues: list[dict] = []
    for item in captions or []:
        if isinstance(item, (list, tuple)) and len(item) >= 3:
            st, ed, txt = float(item[0]), float(item[1]), str(item[2] or "").strip()
        elif isinstance(item, dict):
            st = float(item.get("start") or 0.0)
            ed = float(item.get("end") or st + 0.5)
            txt = str(item.get("text") or "").strip()
        else:
            continue
        if not txt:
            continue
        st = max(0.0, min(st, audio_dur))
        ed = max(st + 0.12, min(ed, audio_dur))
        cues.append({"start": round(st, 3), "end": round(ed, 3), "text": txt})

    if not cues:
        cues = [{"start": 0.0, "end": round(max(1.0, audio_dur), 3), "text": "核心知识点拆解"}]

    # Split overly long cues (> 18 chars) proportionally so Markmap bottom subtitles stay crisp single-line
    refined_cues = _split_cues_single_line(cues, max_chars=18)

    # Check whether captions already came from an authoritative user-uploaded SRT (never overwrite exact SRT timing!)
    eff_work = work_dir or video_dir.parent.parent
    custom_meta: dict = {}
    custom_meta_path = eff_work / "custom_audio_meta.json"
    if custom_meta_path.is_file():
        try:
            parsed_cm = json.loads(custom_meta_path.read_text(encoding="utf-8"))
            if isinstance(parsed_cm, dict):
                custom_meta = parsed_cm
        except (OSError, ValueError):
            custom_meta = {}
    custom_tsrc = str(custom_meta.get("timing_source") or "")
    authoritative_srt = custom_tsrc.startswith("custom_srt") or custom_tsrc == "custom_audio_whisper_draft_aligned"

    # Run offline Whisper forced alignment so subtitles, shots, and strokes lock tightly to true voice timing!
    should_align = (
        False
        if authoritative_srt
        else (
            use_whisper
            if use_whisper is not None
            else (audio_dur >= 1.2 and not os.environ.get("PYTEST_CURRENT_TEST"))
        )
    )
    timing_source = custom_tsrc if authoritative_srt else "measured_narration_segments"
    alignment_match_ratio: float | None = (
        float(custom_meta["alignment_match_ratio"])
        if authoritative_srt and custom_meta.get("alignment_match_ratio") is not None
        else None
    )
    alignment_warning: str = str(custom_meta.get("alignment_warning") or "")
    if should_align:
        whisper_words = _offline_whisper_words(
            out_wav,
            audio_dur,
            work_dir=eff_work,
            initial_prompt=_WHISPER_SIMPLIFIED_ZH_HINT,
        )
        if whisper_words:
            aligned_cues, ok, ratio = align_cues_with_whisper_words_detailed(refined_cues, whisper_words, audio_dur)
            alignment_match_ratio = ratio
            if ok:
                refined_cues = aligned_cues
                timing_source = "offline_word_alignment"
                if ratio < 0.50:
                    alignment_warning = f"语音词级匹配率偏低（{int(ratio * 100)}%），请预览确认字幕与口播节奏"
            else:
                alignment_warning = f"离线 Whisper 对齐匹配率不足（{int(ratio * 100)}%），已退回分段估算时间轴"
        else:
            alignment_warning = "未检测到本机 Whisper 模型，已退回分段估算时间轴"

    sentences: list[list[dict]] = []
    cur_sent: list[dict] = []
    for c in refined_cues:
        cur_sent.append(c)
        if c["text"][-1] in "。？！!?" or len(cur_sent) >= 3:
            sentences.append(cur_sent)
            cur_sent = []
    if cur_sent:
        sentences.append(cur_sent)

    t_out, s_out = [], []
    for idx, cls in enumerate(sentences):
        clauses = [
            {
                "text": c["text"],
                "start": round(c["start"], 3),
                "end": round(c["end"], 3),
                "dur": round(max(0.08, c["end"] - c["start"]), 3),
            }
            for c in cls
        ]
        t_out.append({
            "i": idx,
            "text": "".join(c["text"] for c in cls),
            "start": clauses[0]["start"],
            "end": clauses[-1]["end"],
            "clauses": clauses,
        })
        s_out.append({
            "text": "".join(c["text"] for c in cls),
            "clauses": [c["text"] for c in cls],
        })

    total = round(max(audio_dur, t_out[-1]["end"] if t_out else 1.0), 3)
    script_data = {"voice": "真人配音" if authoritative_srt else "统一配音", "audio": "../assets/audio/demo_tts.wav", "sentences": s_out}
    timing_data = {
        "sr": 48000,
        "total": total,
        "audio": "assets/audio/demo_tts.wav",
        "timing_source": timing_source,
        "alignment_match_ratio": alignment_match_ratio,
        "alignment_warning": alignment_warning,
        "sentences": t_out,
    }
    (video_dir / "script.json").write_text(json.dumps(script_data, ensure_ascii=False, indent=1), encoding="utf-8")
    (video_dir / "timing.json").write_text(json.dumps(timing_data, ensure_ascii=False, indent=1), encoding="utf-8")
    if work_dir is not None:
        try:
            write_srt_from_timing(timing_data, Path(work_dir) / "narration.srt")
        except OSError:
            pass
    return timing_data


def _pick_kw(node_text: str) -> str | None:
    """Pick a crisp 2-6 char keyword inside node_text (digits/amounts/core nouns) for glyph-level circling/highlighting."""
    txt = str(node_text or "").strip()
    if len(txt) <= 4:
        return None
    # Prefer numeric + unit phrases like "50万" / "180天" / "3倍" / "88%"
    m_num = re.search(r"\d+(?:\.\d+)?\s*(?:万|亿|元|块|天|年|岁|倍|%|成|层|步|项|种|条)", txt)
    if m_num and 2 <= len(m_num.group(0)) <= 7:
        return m_num.group(0)
    # Prefer quoted phrase
    m_q = re.search(r'[“"「]([^”"」]{2,6})[”"」]', txt)
    if m_q:
        return m_q.group(1)
    # Prefer phrase after colon or middle core chunk
    for sep in ("：", ":", "≠", "="):
        if sep in txt:
            tail = txt.split(sep, 1)[1].strip()
            if 2 <= len(tail) <= 6:
                return tail
    # Core 2-4 chars avoiding punctuation
    clean_chunks = [c for c in re.split(r"[，,。！？!?\s：:、/（）()\"“”]+", txt) if 2 <= len(c) <= 6]
    if clean_chunks:
        return clean_chunks[-1]
    return txt[:4]


def _subtree_indices(nodes: list[dict], root_idx: int) -> list[int]:
    out: list[int] = []
    stack = [root_idx]
    seen: set[int] = set()
    while stack:
        cur = stack.pop(0)
        if cur in seen or not (0 <= cur < len(nodes)):
            continue
        seen.add(cur)
        out.append(cur)
        for ch in nodes[cur].get("children") or []:
            stack.append(int(ch))
    return sorted(out)


def _anchor_seconds(at: dict, timing: dict) -> float:
    if "t" in at and at["t"] is not None:
        return float(at["t"])
    if "endMinus" in at and at["endMinus"] is not None:
        return max(0.0, float(timing["total"]) - float(at["endMinus"]))
    sents = timing.get("sentences") or []
    s_idx = max(0, min(len(sents) - 1, int(at.get("s") or 0)))
    clauses = sents[s_idx].get("clauses") or []
    c_idx = max(0, min(len(clauses) - 1, int(at.get("c") or 0)))
    cl = clauses[c_idx]
    frac = float(at.get("frac") or 0.0)
    off = float(at.get("off") or 0.0)
    return max(0.0, float(cl["start"]) + frac * (float(cl["end"]) - float(cl["start"])) + off)


def _estimate_stroke_dur(stroke: dict) -> float:
    if stroke.get("dur") is not None:
        return float(stroke["dur"])
    kind = stroke.get("kind", "")
    txt = str(stroke.get("text") or "")
    if kind == "sticky":
        return 0.16 + max(0.5, min(1.8, 0.18 + 0.28 * len(txt)))
    if kind == "brace":
        return 0.95 + (max(0.4, min(1.4, 0.18 + 0.28 * len(txt))) if txt else 0.0)
    if kind == "label":
        return max(0.6, min(1.6, 0.25 + 0.28 * len(txt)))
    if kind == "circle":
        return 0.95 if stroke.get("kw") else 1.25
    if kind in ("underline", "strike", "arrow"):
        return 0.85
    if kind == "highlight":
        return 0.6
    if kind in ("mark", "num"):
        return 0.65
    return 0.9


def _node_rect(node: dict) -> tuple[float, float, float, float] | None:
    r = node.get("cardRect") or node.get("textRect")
    if not isinstance(r, dict):
        return None
    try:
        return (float(r["x"]), float(r["y"]), float(r["w"]), float(r["h"]))
    except (KeyError, TypeError, ValueError):
        return None


def _union_rects(rects: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float] | None:
    if not rects:
        return None
    x0 = min(r[0] for r in rects)
    y0 = min(r[1] for r in rects)
    x1 = max(r[0] + r[2] for r in rects)
    y1 = max(r[1] + r[3] for r in rects)
    return (x0, y0, x1 - x0, y1 - y0)


def _rects_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    pad: float = 3.0,
) -> bool:
    return not (
        a[0] + a[2] + pad <= b[0]
        or b[0] + b[2] + pad <= a[0]
        or a[1] + a[3] + pad <= b[1]
        or b[1] + b[3] + pad <= a[1]
    )


def _node_wing(nodes: list[dict], nid: int) -> str:
    """Return 'root', 'left', or 'right' relative to root card center (critical for layout: two-sided)."""
    if not nodes or nid <= 0 or nid >= len(nodes):
        return "root"
    root_r = _node_rect(nodes[0])
    cur_r = _node_rect(nodes[nid])
    if root_r is not None and cur_r is not None:
        root_cx = root_r[0] + root_r[2] * 0.5
        cur_cx = cur_r[0] + cur_r[2] * 0.5
        if cur_cx < root_cx - 10.0:
            return "left"
        return "right"
    return "right"


def _outer_stroke_box(
    st: dict,
    nodes: list[dict],
) -> tuple[float, float, float, float] | None:
    """Compute world-space bounding box matching build_timeline.mjs for outer strokes."""
    kind = st.get("kind")
    targets = st.get("targets") or []
    t_rects = [r for r in (_node_rect(nodes[t]) for t in targets if 0 <= t < len(nodes)) if r is not None]
    rect = _union_rects(t_rects)
    if rect is None:
        return None
    rx, ry, rw, rh = rect
    if kind == "mark":
        shape = st.get("shape") or "cross"
        size = float(st.get("size") or (10.5 if shape == "star" else 9.5))
        dx = float(st["dx"]) if st.get("dx") is not None else 10.0
        dy = float(st["dy"]) if st.get("dy") is not None else 2.0
        cx = rx + rw + dx
        cy = ry + dy
        rad = size + 3.0
        return (cx - rad, cy - rad, rad * 2.0, rad * 2.0)
    if kind == "num":
        dx = float(st["dx"]) if st.get("dx") is not None else 11.0
        dy = float(st["dy"]) if st.get("dy") is not None else 0.0
        cx = rx + rw + dx
        cy = ry + dy
        rad = 15.0
        return (cx - rad, cy - rad, rad * 2.0, rad * 2.0)
    if kind == "label":
        txt = str(st.get("text") or "")
        size = float(st.get("size") or 20.0)
        est = math.ceil(len(txt) * size * 1.04)
        dx = float(st.get("dx") or 0.0)
        dy = float(st.get("dy") or 0.0)
        place = st.get("place") or "right"
        if place == "below":
            x, y, anchor = rx + 4.0 + dx, ry + rh + 34.0 + dy, "start"
        elif place == "above":
            x, y, anchor = rx + 4.0 + dx, ry - 12.0 + dy, "start"
        elif place == "left":
            x, y, anchor = rx - 22.0 + dx, ry + rh * 0.5 + 7.0 + dy, "end"
        else:
            x, y, anchor = rx + rw + 22.0 + dx, ry + rh * 0.5 + 7.0 + dy, "start"
        bx = (x - est - 4.0) if anchor == "end" else (x - 2.0)
        return (bx, y - size * 1.05, est + 6.0, size * 1.4)
    if kind == "brace":
        side = st.get("side") or "right"
        d = -1.0 if side == "left" else 1.0
        bdx = float(st.get("dx") or 0.0)
        xa = (rx + rw + 9.0 if d > 0 else rx - 9.0) + bdx
        xt = xa + d * 18.0
        b_box = (min(xa, xt) - 4.0, ry, abs(xt - xa) + 8.0, rh)
        txt = str(st.get("text") or "")
        if txt:
            size = float(st.get("size") or 20.0)
            est = math.ceil(len(txt) * size * 1.05) + 6.0
            tx = xt + d * 8.0
            ty = ry + rh * 0.5 + size * 0.36
            tb = (tx - 2.0 if d > 0 else tx - est, ty - size * 1.05, est, size * 1.4)
            return _union_rects([b_box, tb])
        return b_box
    if kind == "sticky":
        txt = str(st.get("text") or "")
        size = float(st.get("size") or 22.0)
        max_chars = int(st.get("maxChars") or 8)
        lines: list[str] = []
        for ln in txt.split("\n"):
            for i_s in range(0, max(1, len(ln)), max_chars):
                part = ln[i_s : i_s + max_chars]
                if part:
                    lines.append(part)
        if not lines:
            lines = ["重点"]
        pad_x, pad_y = 14.0, 11.0
        line_h = round(size * 1.36)
        max_len = max(len(ln) for ln in lines)
        w = round(max_len * size * 1.04 + pad_x * 2.0)
        h = round(pad_y * 2.0 + len(lines) * line_h)
        place = st.get("place") or "right"
        gap = float(st["gap"]) if st.get("gap") is not None else 24.0
        dx = float(st.get("dx") or 0.0)
        dy = float(st.get("dy") or 0.0)
        cx, cy = rx + rw * 0.5, ry + rh * 0.5
        if place == "below":
            bx, by = cx - w * 0.5 + dx, ry + rh + gap + dy
            tail_box = (cx + dx - 10.0, ry + rh + 6.0 + dy, 20.0, gap)
        elif place == "above":
            bx, by = cx - w * 0.5 + dx, ry - h - gap + dy
            tail_box = (cx + dx - 10.0, ry - gap + dy, 20.0, gap)
        elif place == "left":
            bx, by = rx - w - gap + dx, cy - h * 0.5 + dy
            tail_box = (rx - gap + dx, cy + dy - 10.0, gap, 20.0)
        else:
            bx, by = rx + rw + gap + dx, cy - h * 0.5 + dy
            tail_box = (rx + rw + 6.0 + dx, cy + dy - 10.0, gap, 20.0)
        return _union_rects([(bx - 4.0, by - 4.0, w + 8.0, h + 8.0), tail_box])
    return None


def _downgrade_to_internal_stroke(st: dict, nodes: list[dict], prefer: str = "underline") -> dict:
    """Convert a colliding outer annotation into a clean card-internal keyword underline/highlight."""
    nid = int((st.get("targets") or [0])[0])
    ntxt = str(nodes[nid].get("text") or "") if 0 <= nid < len(nodes) else ""
    kw = _pick_kw(ntxt)
    out = {
        "kind": prefer,
        "targets": [nid],
        "at": st.get("at") or {"t": 0.5},
        "seed": st.get("seed", 101),
        "_t0": st.get("_t0", 0.5),
    }
    if kw and kw in ntxt:
        out["kw"] = kw
    if st.get("dur") is not None:
        out["dur"] = st["dur"]
    return out


def _node_chapter_id(nodes: list[dict], nid: int) -> int:
    """Return the depth-1 chapter ancestor ID for node `nid`, or -1 for root/invalid."""
    cur = int(nid)
    seen: set[int] = set()
    while 0 <= cur < len(nodes) and cur not in seen:
        seen.add(cur)
        d = int(nodes[cur].get("depth") or 0)
        if d == 1:
            return cur
        par = int(nodes[cur].get("parent", -1))
        if par < 0:
            break
        cur = par
    return -1


def _subtree_node_ids(nodes: list[dict], root_id: int) -> list[int]:
    out: list[int] = []
    stack = [int(root_id)]
    seen: set[int] = set()
    while stack:
        cur = stack.pop()
        if not (0 <= cur < len(nodes)) or cur in seen:
            continue
        seen.add(cur)
        out.append(cur)
        children = [int(c) for c in (nodes[cur].get("children") or []) if 0 <= int(c) < len(nodes)]
        for c in reversed(children):
            stack.append(c)
    return out


def _chapter_focus_groups(nodes: list[dict]) -> list[dict]:
    """Partition the mindmap into readable 3–10 card camera focus groups ordered by chapter."""
    groups: list[dict] = []
    chapters = [int(n["i"]) for n in nodes if int(n.get("depth") or 0) == 1]
    for ch_id in chapters:
        all_ids = _subtree_node_ids(nodes, ch_id)
        if not all_ids:
            continue
        if len(all_ids) <= 10:
            txt = " ".join(str(nodes[i].get("text") or "") for i in all_ids)
            groups.append({"chapter_id": ch_id, "fit": sorted(all_ids), "text": txt})
            continue
        d2_children = [int(c) for c in (nodes[ch_id].get("children") or []) if 0 <= int(c) < len(nodes)]
        if d2_children:
            for d2 in d2_children:
                sub = _subtree_node_ids(nodes, d2)
                if len(sub) <= 9:
                    fit = sorted({ch_id, *sub})
                    txt = " ".join(str(nodes[i].get("text") or "") for i in fit)
                    groups.append({"chapter_id": ch_id, "fit": fit, "text": txt})
                else:
                    rest = sub[1:]
                    for start_k in range(0, len(rest), 7):
                        fit = sorted({ch_id, d2, *rest[start_k : start_k + 7]})
                        txt = " ".join(str(nodes[i].get("text") or "") for i in fit)
                        groups.append({"chapter_id": ch_id, "fit": fit, "text": txt})
        else:
            rest = all_ids[1:]
            for start_k in range(0, len(rest), 7):
                fit = sorted({ch_id, *rest[start_k : start_k + 7]})
                txt = " ".join(str(nodes[i].get("text") or "") for i in fit)
                groups.append({"chapter_id": ch_id, "fit": fit, "text": txt})
    return groups


def _active_shot_index(shots: list[dict], t_sec: float) -> int:
    idx = 0
    for si, sh in enumerate(shots):
        if float(sh.get("_t", 0.0)) <= t_sec + 1e-6:
            idx = si
    return idx


def _clauses_text_in_window(clauses: list[dict], t0: float, t1: float) -> str:
    return " ".join(
        str(cl.get("text") or "")
        for cl in clauses
        if float(cl.get("end", 0.0)) > t0 + 0.02 and float(cl.get("start", 0.0)) < t1 - 0.02
    ).strip()


def _pick_clause_boundary(clauses: list[dict], lo: float, hi: float, target_t: float) -> float:
    best = None
    best_dist = 1e9
    for cl in clauses:
        cand = round(max(0.0, float(cl.get("start", 0.0)) - 0.18), 3)
        if lo <= cand <= hi:
            d = abs(cand - target_t)
            if d < best_dist:
                best_dist = d
                best = cand
    return best if best is not None else round(max(lo, min(hi, target_t)), 3)


def _pick_best_in_frame_node(
    fit_ids: list[int],
    nodes: list[dict],
    spoken_text: str,
    *,
    prefer_text: str = "",
) -> int:
    """Choose the best-matching visible card inside `fit_ids` (preferring detail/leaf cards over root)."""
    cands = [i for i in fit_ids if 0 <= i < len(nodes) and int(nodes[i].get("depth") or 0) >= 1]
    if not cands:
        cands = [i for i in fit_ids if 0 <= i < len(nodes)]
    if not cands:
        return 0
    best_nid = cands[0]
    best_score = -1e9
    for nid in cands:
        ntxt = str(nodes[nid].get("text") or "")
        depth = int(nodes[nid].get("depth") or 0)
        is_leaf = not (nodes[nid].get("children") or [])
        score = _text_overlap_score(spoken_text, ntxt)
        if prefer_text:
            score += 0.45 * _text_overlap_score(prefer_text, ntxt)
        if depth >= 2:
            score += 0.35
        if is_leaf:
            score += 0.25
        if score > best_score:
            best_score = score
            best_nid = nid
    return best_nid


def _sanitize_and_solve_storyboard(
    raw_sb: dict,
    layout: dict,
    timing: dict,
    *,
    owner_persona: dict | None = None,
    prompt: str = "",
    markmap_style: str = "rich",
    badge_enabled: bool | None = None,
) -> dict:
    """Validate every node index, `kw`, wing direction, 2D spatial collisions, contiguous `num`, and zero-drift timing."""
    nodes = layout.get("nodes") or []
    n_nodes = len(nodes)
    total = float(timing.get("total") or 6.0)
    opts = render_options(prompt)
    has_geometry = any(_node_rect(n) is not None for n in nodes)
    clauses = _flatten_timing_clauses(timing)
    focus_groups = _chapter_focus_groups(nodes)

    # 1. Sanitize shots
    raw_shots = raw_sb.get("shots") if isinstance(raw_sb.get("shots"), list) else []
    shots: list[dict] = []
    for idx, sh in enumerate(raw_shots):
        if not isinstance(sh, dict):
            continue
        fit = sh.get("fit")
        if fit != "all":
            if not isinstance(fit, list):
                continue
            valid_fit = sorted({int(x) for x in fit if isinstance(x, int) and 0 <= x < n_nodes})
            if not valid_fit:
                continue
            fit = valid_fit
        at = sh.get("at") if isinstance(sh.get("at"), dict) else {"t": 0.0}
        t_val = 0.0 if idx == 0 else _anchor_seconds(at, timing)
        dur = 0.0 if idx == 0 else max(0.45, min(1.35, float(sh.get("dur") or 0.9)))
        shots.append({"at": {"t": round(t_val, 3)}, "fit": fit, "dur": round(dur, 2), "_t": t_val})

    if not shots:
        shots = [{"at": {"t": 0.0}, "fit": "all", "dur": 0.0, "_t": 0.0}]
    else:
        shots[0]["at"] = {"t": 0.0}
        shots[0]["dur"] = 0.0
        shots[0]["_t"] = 0.0
    dedup_shots = [shots[0]]
    for sh in sorted(shots[1:], key=lambda x: x["_t"]):
        if sh["_t"] >= dedup_shots[-1]["_t"] + 1.15 and sh["_t"] < total - 0.35:
            dedup_shots.append(sh)
    if total >= 4.5 and dedup_shots[-1]["fit"] != "all":
        end_t = max(dedup_shots[-1]["_t"] + 1.1, total - 1.35)
        if end_t < total - 0.25:
            dedup_shots.append({"at": {"t": round(end_t, 3)}, "fit": "all", "dur": 1.05, "_t": end_t})
    shots = dedup_shots

    # 1b. Hard Invariant #1 — Opening Panorama Guard (never freeze > 4.5s on overview when total >= 12s)
    if total >= 12.0 and focus_groups and shots[0]["fit"] == "all":
        open_cut_t = _pick_clause_boundary(clauses, 1.8, 4.3, 3.0)
        if len(shots) >= 2 and shots[1]["fit"] != "all":
            if 4.5 < shots[1]["_t"] <= 9.5:
                shots[1]["_t"] = open_cut_t
                shots[1]["at"] = {"t": round(open_cut_t, 3)}
            elif shots[1]["_t"] > 9.5:
                win_txt = _clauses_text_in_window(clauses, open_cut_t, min(shots[1]["_t"], open_cut_t + 9.0))
                best_grp = max(
                    focus_groups,
                    key=lambda g: _text_overlap_score(win_txt, g["text"]) + (0.45 if g["chapter_id"] == focus_groups[0]["chapter_id"] else 0.0),
                )
                shots.insert(1, {"at": {"t": round(open_cut_t, 3)}, "fit": list(best_grp["fit"]), "dur": 0.85, "_t": open_cut_t})
        else:
            win_txt = _clauses_text_in_window(clauses, open_cut_t, min(total - 1.5, open_cut_t + 9.0))
            best_grp = max(
                focus_groups,
                key=lambda g: _text_overlap_score(win_txt, g["text"]) + (0.45 if g["chapter_id"] == focus_groups[0]["chapter_id"] else 0.0),
            )
            shots.insert(1, {"at": {"t": round(open_cut_t, 3)}, "fit": list(best_grp["fit"]), "dur": 0.85, "_t": open_cut_t})

    # 1c. Hard Invariant #2 — Anti-Stall Guard (auto-subdivide >10.5s stalled shot intervals)
    if total >= 14.0 and len(focus_groups) >= 2:
        for _ in range(12):
            inserted = False
            for si in range(len(shots)):
                cur_sh = shots[si]
                cur_t = float(cur_sh["_t"])
                next_t = float(shots[si + 1]["_t"]) if si + 1 < len(shots) else total
                if si == len(shots) - 1 and cur_sh["fit"] == "all":
                    continue
                if next_t - cur_t <= 10.5:
                    continue
                split_t = _pick_clause_boundary(clauses, cur_t + 4.5, next_t - 3.2, (cur_t + next_t) * 0.5)
                if split_t < cur_t + 3.0 or next_t - split_t < 2.4:
                    continue
                win_txt = _clauses_text_in_window(clauses, split_t, min(next_t, split_t + 9.0))
                cur_fit = cur_sh["fit"]
                best_grp = max(
                    focus_groups,
                    key=lambda g: _text_overlap_score(win_txt, g["text"]) + (0.65 if g["fit"] != cur_fit else 0.0),
                )
                shots.insert(si + 1, {"at": {"t": round(split_t, 3)}, "fit": list(best_grp["fit"]), "dur": 0.85, "_t": split_t})
                inserted = True
                break
            if not inserted:
                break

    # 2. Validate strokes against real DOM layout & timing
    VALID_KINDS = {"circle", "underline", "highlight", "mark", "num", "label", "brace", "arrow", "strike", "sticky"}
    KW_KINDS = {"circle", "underline", "highlight", "strike"}
    OUTER_KINDS = {"mark", "num", "label", "brace", "sticky"}
    raw_strokes = raw_sb.get("strokes") if isinstance(raw_sb.get("strokes"), list) else []
    cleaned_strokes: list[dict] = []
    for idx, st in enumerate(raw_strokes):
        if not isinstance(st, dict):
            continue
        kind = str(st.get("kind") or st.get("type") or "").strip()
        if kind in ("mark_star", "star"):
            kind, item_shape = "mark", "star"
        elif kind in ("mark_check", "check"):
            kind, item_shape = "mark", "check"
        elif kind in ("mark_cross", "cross"):
            kind, item_shape = "mark", "cross"
        else:
            item_shape = None
        if kind not in VALID_KINDS:
            continue
        item = dict(st)
        item["kind"] = kind
        if item_shape and not item.get("shape"):
            item["shape"] = item_shape
        if kind == "arrow":
            fr = item.get("from") if item.get("from") is not None else item.get("from_node")
            to = item.get("to") if item.get("to") is not None else item.get("to_node")
            try:
                fr_i, to_i = int(fr), int(to)
            except (TypeError, ValueError):
                continue
            if not (0 < fr_i < n_nodes and 0 < to_i < n_nodes and fr_i != to_i):
                continue
            item["from"], item["to"] = fr_i, to_i
            item.pop("targets", None)
            item.pop("kw", None)
        else:
            raw_targets = item.get("targets")
            if raw_targets is None:
                for alias in ("target", "nodes", "node", "node_id", "id", "i"):
                    if item.get(alias) is not None:
                        raw_targets = item.get(alias)
                        break
            if isinstance(raw_targets, (int, float)):
                raw_targets = [int(raw_targets)]
            elif isinstance(raw_targets, str) and raw_targets.strip().isdigit():
                raw_targets = [int(raw_targets.strip())]
            if not isinstance(raw_targets, list):
                continue
            valid_t: list[int] = []
            for x in raw_targets:
                try:
                    xi = int(x)
                except (TypeError, ValueError):
                    continue
                if 0 <= xi < n_nodes:
                    valid_t.append(xi)
            if not valid_t:
                continue
            item["targets"] = sorted(set(valid_t)) if kind == "brace" else [valid_t[0]]
            if kind == "brace" and len(item["targets"]) < 2:
                continue
            if kind in KW_KINDS and item.get("kw"):
                kw_str = str(item["kw"]).strip()
                node_txt = str(nodes[item["targets"][0]].get("text") or "")
                if len(item["targets"]) == 1 and kw_str and kw_str in node_txt:
                    item["kw"] = kw_str
                else:
                    item.pop("kw", None)
            else:
                item.pop("kw", None)
        if kind == "mark":
            if item.get("shape") not in ("cross", "check", "star"):
                item["shape"] = "check"
        elif kind == "num":
            raw_dig = item.get("digit") if item.get("digit") is not None else (item.get("num") or item.get("number") or item.get("value"))
            d_str = re.sub(r"[^\d]", "", str(raw_dig or ""))
            if not d_str or int(d_str) < 1 or int(d_str) > 9:
                continue
            item["digit"] = d_str
        elif kind in ("label", "sticky"):
            txt = _strip_inline_markdown(item.get("text") or "")
            if not txt:
                continue
            if len(txt) > 14:
                continue
            item["text"] = txt
        elif kind == "brace" and item.get("text"):
            txt = _strip_inline_markdown(item.get("text") or "")
            if len(txt) > 8:
                item.pop("text", None)
            elif txt:
                item["text"] = txt

        at = item.get("at") if isinstance(item.get("at"), dict) else {"t": 0.5}
        t0 = _anchor_seconds(at, timing)
        item["at"] = {"t": round(t0, 3)}
        item["seed"] = int(item.get("seed") or (101 + idx * 7))
        item["_t0"] = t0
        cleaned_strokes.append(item)

    cleaned_strokes.sort(key=lambda x: x["_t0"])

    # 2b. Enforce contiguous `num` (① ② ③...) per parent — zero orphan ② or ③!
    nums_by_parent: dict[int, list[dict]] = {}
    for st in cleaned_strokes:
        if st["kind"] == "num":
            nid = st["targets"][0]
            par = int(nodes[nid].get("parent", -1))
            nums_by_parent.setdefault(par, []).append(st)
    valid_num_parents: set[int] = set()
    invalid_num_ids: set[int] = set()
    for par, items in nums_by_parent.items():
        seen_nids: set[int] = set()
        seen_digits: set[int] = set()
        kept: list[dict] = []
        for it in items:
            nid = it["targets"][0]
            d = int(it["digit"])
            if nid in seen_nids or d in seen_digits:
                invalid_num_ids.add(id(it))
                continue
            seen_nids.add(nid)
            seen_digits.add(d)
            kept.append(it)
        expected = set(range(1, len(kept) + 1))
        if len(kept) >= 2 and seen_digits == expected:
            valid_num_parents.add(par)
        else:
            for it in kept:
                invalid_num_ids.add(id(it))

    normalized_strokes: list[dict] = []
    for st in cleaned_strokes:
        if st["kind"] == "num" and id(st) in invalid_num_ids:
            normalized_strokes.append(_downgrade_to_internal_stroke(st, nodes, prefer="underline"))
            continue
        # Never place a `brace` on the exact same parent group that already has ①②③ `num` markers
        if st["kind"] == "brace":
            b_parents = {int(nodes[t].get("parent", -1)) for t in st["targets"]}
            if b_parents & valid_num_parents:
                continue
        normalized_strokes.append(st)

    # 2c. Wing-aware placement + true 2D spatial bounding-box collision solver (0 overlaps, 0 covered cards!)
    all_card_boxes: list[tuple[int, tuple[float, float, float, float]]] = []
    for n in nodes:
        nr = _node_rect(n)
        if nr is not None:
            all_card_boxes.append((int(n["i"]), nr))
    placed_outer_boxes: list[tuple[float, float, float, float]] = []
    used_outer_text_by_parent: set[tuple[int, str]] = set()
    used_outer_node: set[int] = set()

    def _box_is_clear(box: tuple[float, float, float, float]) -> bool:
        for _, cbox in all_card_boxes:
            if _rects_overlap(box, cbox, pad=2.5):
                return False
        for obox in placed_outer_boxes:
            if _rects_overlap(box, obox, pad=4.0):
                return False
        return True

    spatially_solved: list[dict] = []
    for st in normalized_strokes:
        kind = st["kind"]
        if kind not in OUTER_KINDS:
            spatially_solved.append(st)
            continue

        targets = st["targets"]
        primary_nid = targets[0]
        par_id = int(nodes[primary_nid].get("parent", -1))
        wing = _node_wing(nodes, primary_nid)
        outer_side = "left" if wing == "left" else "right"
        is_leaf = not (nodes[primary_nid].get("children") or [])

        # Deduplicate repeated outer text under the same parent (prevents double '疾病关爱金'!)
        outer_txt = str(st.get("text") or "").strip()
        if outer_txt and kind in ("brace", "label", "sticky"):
            norm_key = (par_id, re.sub(r"\s+", "", outer_txt))
            if norm_key in used_outer_text_by_parent:
                spatially_solved.append(_downgrade_to_internal_stroke(st, nodes, prefer="highlight"))
                continue

        # On a single node, never stack two outer markers (e.g. star + num, or label + sticky)
        if kind != "brace" and primary_nid in used_outer_node:
            spatially_solved.append(_downgrade_to_internal_stroke(st, nodes, prefer="underline"))
            continue

        # Always align outer orientation to true wing direction so left-wing annotations never invade parent cards!
        if kind == "brace":
            st["side"] = outer_side
        elif kind in ("sticky", "label"):
            cur_place = st.get("place") or outer_side
            if wing == "left" and cur_place == "right":
                st["place"] = "left"
            elif wing == "right" and cur_place == "left":
                st["place"] = "right"
            elif not is_leaf and cur_place in ("left", "right"):
                st["place"] = "below"
        elif kind in ("mark", "num"):
            nr = _node_rect(nodes[primary_nid])
            if nr is not None:
                card_w = nr[2]
                if wing == "left":
                    st["dx"] = round(-(card_w + (11.0 if kind == "num" else 10.0)), 1)
                else:
                    st["dx"] = 11.0 if kind == "num" else 10.0

        if not has_geometry:
            if outer_txt and kind in ("brace", "label", "sticky"):
                used_outer_text_by_parent.add((par_id, re.sub(r"\s+", "", outer_txt)))
            if kind != "brace":
                used_outer_node.add(primary_nid)
            spatially_solved.append(st)
            continue

        # Build ordered collision-free candidate variants for this outer annotation
        candidates: list[dict] = []
        if kind == "brace":
            step = -14.0 if outer_side == "left" else 14.0
            for mult in (0, 1, 2):
                cand = dict(st)
                cand["side"] = outer_side
                if mult > 0:
                    cand["dx"] = round(step * mult, 1)
                candidates.append(cand)
        elif kind in ("sticky", "label"):
            places = ([outer_side, "below", "above"] if is_leaf else ["below", "above", outer_side])
            for pl in places:
                cand = dict(st)
                cand["place"] = pl
                cand.pop("dx", None)
                cand.pop("dy", None)
                candidates.append(cand)
            # Also try small vertical nudge on outer side in case an adjacent sibling's label is right next door
            for dy_off in (-16.0, 16.0):
                cand = dict(st)
                cand["place"] = outer_side
                cand["dy"] = dy_off
                candidates.append(cand)
        elif kind in ("mark", "num"):
            nr = _node_rect(nodes[primary_nid])
            assert nr is not None
            base_dx = -(nr[2] + (12.0 if kind == "num" else 11.0)) if wing == "left" else (12.0 if kind == "num" else 11.0)
            # Also compute outward alignment past sibling group's widest edge so short siblings don't collide with tall ones
            sib_rects = [
                _node_rect(nodes[int(cid)])
                for cid in (nodes[par_id].get("children") or [])
                if 0 <= par_id < n_nodes and 0 <= int(cid) < n_nodes
            ]
            sib_rects = [r for r in sib_rects if r is not None]
            ext_dx = base_dx
            if sib_rects:
                if wing == "left":
                    min_x = min(r[0] for r in sib_rects)
                    ext_dx = min(base_dx, (min_x - 13.0) - (nr[0] + nr[2]))
                else:
                    max_x = max(r[0] + r[2] for r in sib_rects)
                    ext_dx = max(base_dx, (max_x + 13.0) - (nr[0] + nr[2]))
            for dx_try, dy_try in (
                (base_dx, 2.0 if kind == "mark" else 0.0),
                (base_dx, nr[3] * 0.5),
                (ext_dx, nr[3] * 0.5),
                (ext_dx + (-12.0 if wing == "left" else 12.0), nr[3] * 0.5),
            ):
                cand = dict(st)
                cand["dx"] = round(dx_try, 1)
                cand["dy"] = round(dy_try, 1)
                candidates.append(cand)

        accepted: dict | None = None
        accepted_box: tuple[float, float, float, float] | None = None
        for cand in candidates:
            box = _outer_stroke_box(cand, nodes)
            if box is not None and _box_is_clear(box):
                accepted = cand
                accepted_box = box
                break

        if accepted is not None and accepted_box is not None:
            placed_outer_boxes.append(accepted_box)
            if outer_txt and kind in ("brace", "label", "sticky"):
                used_outer_text_by_parent.add((par_id, re.sub(r"\s+", "", outer_txt)))
            if kind != "brace":
                used_outer_node.add(primary_nid)
            spatially_solved.append(accepted)
        else:
            # No collision-free outer spot: cleanly downgrade to card-internal highlight/underline (ZERO overlap!)
            prefer = "highlight" if kind in ("sticky", "brace") else "underline"
            spatially_solved.append(_downgrade_to_internal_stroke(st, nodes, prefer=prefer))

    # Re-verify `num` contiguity in case a colliding `num` was downgraded above
    post_nums_by_par: dict[int, list[dict]] = {}
    for st in spatially_solved:
        if st["kind"] == "num":
            par = int(nodes[st["targets"][0]].get("parent", -1))
            post_nums_by_par.setdefault(par, []).append(st)
    bad_post_nums: set[int] = set()
    for par, items in post_nums_by_par.items():
        digs = {int(it["digit"]) for it in items}
        if len(items) < 2 or digs != set(range(1, len(items) + 1)):
            for it in items:
                bad_post_nums.add(id(it))
    if bad_post_nums:
        spatially_solved = [
            (_downgrade_to_internal_stroke(st, nodes, prefer="underline") if id(st) in bad_post_nums else st)
            for st in spatially_solved
        ]

    # 2d. Clean Whiteboard style enforcement (benchmark parity: 100% card-internal highlight/underline/circle/strike)
    if str(markmap_style or "").strip().lower() == "clean":
        max_circles = max(2, int(round(total / 14.0)))
        circles_kept = 0
        clean_strokes: list[dict] = []
        for idx_c, st in enumerate(spatially_solved):
            kind = st["kind"]
            if kind in OUTER_KINDS or kind == "arrow":
                pref = "highlight" if (idx_c % 2 == 0) else "underline"
                if kind == "arrow":
                    nid = int(st.get("to") or st.get("from") or 0)
                    st = {**st, "targets": [nid]}
                clean_strokes.append(_downgrade_to_internal_stroke(st, nodes, prefer=pref))
            elif kind == "circle":
                if circles_kept < max_circles:
                    circles_kept += 1
                    clean_strokes.append(st)
                else:
                    clean_strokes.append(_downgrade_to_internal_stroke(st, nodes, prefer="underline"))
            else:
                # Guarantee card-internal strokes prefer keyword-level kw when a crisp keyword exists
                if kind in ("highlight", "underline") and not st.get("kw") and st.get("targets"):
                    nid = int(st["targets"][0])
                    ntxt = str(nodes[nid].get("text") or "") if 0 <= nid < n_nodes else ""
                    kw_auto = _pick_kw(ntxt)
                    if kw_auto and kw_auto in ntxt:
                        st = {**st, "kw": kw_auto}
                clean_strokes.append(st)
        spatially_solved = clean_strokes

    # 2e. Hard Invariant #3 — 100% In-Frame Stroke Enforcement (ZERO off-screen drawing!)
    in_frame_strokes: list[dict] = []
    for idx_f, st in enumerate(spatially_solved):
        t0 = float(st.get("_t0", 0.0))
        si = _active_shot_index(shots, t0)
        sh = shots[si]
        if sh["fit"] == "all":
            in_frame_strokes.append(st)
            continue
        fit_set = set(sh["fit"])
        t_ids = (
            [int(st["from"]), int(st["to"])]
            if st["kind"] == "arrow"
            else [int(x) for x in (st.get("targets") or [])]
        )
        if t_ids and all(tid in fit_set for tid in t_ids):
            in_frame_strokes.append(st)
            continue

        # Case A: stroke targets belong to the NEXT shot arriving within <= 1.25s -> snap right after arrival
        if si + 1 < len(shots):
            nxt_sh = shots[si + 1]
            nxt_t = float(nxt_sh["_t"])
            nxt_fit = nxt_sh["fit"]
            if (
                0.0 < (nxt_t - t0) <= 1.25
                and (nxt_fit == "all" or (t_ids and all(tid in set(nxt_fit) for tid in t_ids)))
            ):
                new_t = round(nxt_t + 0.35, 3)
                st = {**st, "_t0": new_t, "at": {"t": new_t}}
                in_frame_strokes.append(st)
                continue

        # Case B: target(s) belong to the same chapter and expanding active fit keeps camera compact (<= 12 cards)
        fit_chapters = {_node_chapter_id(nodes, fid) for fid in fit_set} - {-1}
        target_chapters = {_node_chapter_id(nodes, tid) for tid in t_ids} - {-1}
        expanded = fit_set | set(t_ids)
        if t_ids and target_chapters and target_chapters.issubset(fit_chapters) and len(expanded) <= 12:
            sh["fit"] = sorted(expanded)
            in_frame_strokes.append(st)
            continue

        # Case C: cross-chapter hallucination -> re-anchor cleanly onto best-matching visible card in active shot!
        spoken_win = _clauses_text_in_window(clauses, max(0.0, t0 - 1.0), t0 + 2.0)
        best_nid = _pick_best_in_frame_node(
            sh["fit"],
            nodes,
            spoken_win,
            prefer_text=str(st.get("kw") or st.get("text") or ""),
        )
        pref_kind = "highlight" if (idx_f % 2 == 0) else "underline"
        reanchored = _downgrade_to_internal_stroke({**st, "targets": [best_nid]}, nodes, prefer=pref_kind)
        in_frame_strokes.append(reanchored)
    spatially_solved = in_frame_strokes

    # 3. Anti-drift temporal collision & cross-shot solver (guarantee 0 WARN AND < 0.85s max drift!)
    spatially_solved.sort(key=lambda x: x["_t0"])
    final_strokes: list[dict] = []
    prev_end = 0.0
    for st in spatially_solved:
        orig_t0 = float(st["_t0"])
        t0 = orig_t0
        if t0 < prev_end + 0.06:
            # Try mildly compressing previous stroke's duration before pushing current stroke behind audio
            if final_strokes:
                prev_st = final_strokes[-1]
                prev_t0 = float(prev_st["at"]["t"])
                target_prev_dur = round(orig_t0 - prev_t0 - 0.06, 2)
                if target_prev_dur >= 0.34:
                    prev_st["dur"] = target_prev_dur
                    prev_end = prev_t0 + target_prev_dur
                    t0 = orig_t0
            if t0 < prev_end + 0.06:
                t0 = prev_end + 0.06
        # Never snowball more than 0.85s behind its true spoken timestamp!
        if t0 - orig_t0 > 0.85:
            continue
        shot_idx = 0
        for si, sh in enumerate(shots):
            if sh["_t"] <= t0:
                shot_idx = si
        next_shot_t = shots[shot_idx + 1]["_t"] if shot_idx + 1 < len(shots) else (total + 0.85)
        avail = next_shot_t - t0 - 0.12
        est_dur = _estimate_stroke_dur(st)
        if avail < 0.36:
            continue
        safe_dur = round(min(est_dur, max(0.32, avail - 0.05)), 2)
        st["at"] = {"t": round(t0, 3)}
        st["dur"] = safe_dur
        prev_end = t0 + safe_dur
        st.pop("_t0", None)
        final_strokes.append(st)

    # 3b. Opening First-Stroke + No-Silent-Focus-Shot Guard (zero dead-air stretches!)
    def _try_insert_card_stroke(t_cand: float, shot_idx: int, prefer_kind: str, seed_val: int) -> bool:
        sh = shots[shot_idx]
        next_t = float(shots[shot_idx + 1]["_t"]) if shot_idx + 1 < len(shots) else total
        dur_val = round(min(0.65, max(0.36, next_t - t_cand - 0.22)), 2)
        if t_cand < float(sh["_t"]) + 0.12 or t_cand + dur_val > next_t - 0.14:
            return False
        for existing in final_strokes:
            et0 = float(existing["at"]["t"])
            et1 = et0 + float(existing.get("dur") or 0.5)
            if not (t_cand + dur_val + 0.08 <= et0 or t_cand >= et1 + 0.08):
                return False
        fit_ids = (
            list(sh["fit"])
            if sh["fit"] != "all"
            else (list(focus_groups[0]["fit"]) if focus_groups else list(range(min(n_nodes, 6))))
        )
        spoken_win = _clauses_text_in_window(clauses, float(sh["_t"]), next_t)
        nid = _pick_best_in_frame_node(fit_ids, nodes, spoken_win)
        ntxt = str(nodes[nid].get("text") or "") if 0 <= nid < n_nodes else ""
        kw = _pick_kw(ntxt)
        entry: dict = {
            "kind": prefer_kind,
            "targets": [nid],
            "at": {"t": round(t_cand, 3)},
            "dur": dur_val,
            "seed": seed_val,
        }
        if kw and kw in ntxt:
            entry["kw"] = kw
        final_strokes.append(entry)
        return True

    if total >= 12.0 and n_nodes >= 4 and len(shots) >= 2:
        has_early = any(float(st["at"]["t"]) <= 5.2 for st in final_strokes)
        if not has_early:
            early_t = min(float(shots[1]["_t"]) + 0.45, 4.75)
            _try_insert_card_stroke(early_t, 1, "highlight", 701)
        for si in range(1, len(shots)):
            sh = shots[si]
            if sh["fit"] == "all":
                continue
            s_t = float(sh["_t"])
            e_t = float(shots[si + 1]["_t"]) if si + 1 < len(shots) else total
            if e_t - s_t < 4.5:
                continue
            has_in_shot = any(s_t <= float(st["at"]["t"]) < e_t for st in final_strokes)
            if not has_in_shot:
                cand_t = round(s_t + min(0.85, (e_t - s_t) * 0.25), 3)
                _try_insert_card_stroke(cand_t, si, "underline" if (si % 2 == 0) else "highlight", 710 + si * 13)
        final_strokes.sort(key=lambda x: float(x["at"]["t"]))

    # 4. Badge: strictly from owner_persona (supports full 3-line broker card & explicit on/off toggle)
    badge: dict | bool = False
    should_show_badge = (badge_enabled is not False)
    if should_show_badge and isinstance(owner_persona, dict):
        p_name = str(owner_persona.get("name") or "").strip()
        p_role = str(owner_persona.get("industry") or owner_persona.get("role") or "").strip()
        p_org = str(owner_persona.get("org") or "").strip()
        p_lic = str(owner_persona.get("license_no") or "").strip()
        if p_name or p_lic:
            badge = {
                "enabled": True,
                "name": p_name[:12],
                "role": p_role[:16],
                "org": p_org[:28],
                "license_no": p_lic[:36],
                "pos": "bottom-left",
                "left": 40,
                "bottom": 34,
            }

    sub_size = 48 if opts.get("large_captions") else 42
    audio_cfg = {"bgm": False, "sfx": False}
    return {
        "subtitles": {"enabled": True, "size": sub_size, "bottom": 34},
        "badge": badge,
        "audio": audio_cfg,
        "shots": [{k: v for k, v in sh.items() if not k.startswith("_")} for sh in shots],
        "strokes": final_strokes,
    }


def _flatten_timing_clauses(timing: dict) -> list[dict]:
    """Flatten timing.json sentences into ordered spoken clauses with exact start/end/dur seconds."""
    clauses: list[dict] = []
    for s_idx, sent in enumerate(timing.get("sentences") or []):
        raw_cls = sent.get("clauses") or []
        if not raw_cls and sent.get("text"):
            raw_cls = [{
                "text": sent.get("text") or "",
                "start": float(sent.get("start") or 0.0),
                "end": float(sent.get("end") or 0.5),
            }]
        for c_idx, cl in enumerate(raw_cls):
            txt = str(cl.get("text") or "").strip()
            st = float(cl.get("start") or 0.0)
            ed = float(cl.get("end") or (st + 0.4))
            if ed <= st:
                ed = st + 0.25
            clauses.append({
                "s": s_idx,
                "c": c_idx,
                "start": st,
                "end": ed,
                "dur": ed - st,
                "text": txt,
            })
    clauses.sort(key=lambda x: (x["start"], x["end"]))
    return clauses


def _cjk_ngrams(text: str) -> tuple[set[str], set[str], set[str]]:
    clean = re.sub(r"[\s，,。！？!?;；：:、/（）()\"“”'‘’\-—·•\[\]【】《》]+", "", str(text or "")).lower()
    nums = set(re.findall(r"\d+(?:\.\d+)?", clean))
    chars = set(clean)
    bigrams = {clean[i : i + 2] for i in range(len(clean) - 1)} if len(clean) >= 2 else set()
    return chars, bigrams, nums


def _text_overlap_score(clause_text: str, target_text: str) -> float:
    """Compute speech-to-node alignment score (weighted by exact digits, 2-grams, and characters)."""
    if not clause_text or not target_text:
        return 0.0
    c_ch, c_bi, c_num = _cjk_ngrams(clause_text)
    t_ch, t_bi, t_num = _cjk_ngrams(target_text)
    if not c_ch or not t_ch:
        return 0.0
    score = 0.0
    if c_num and t_num:
        score += 4.0 * len(c_num & t_num)
    if c_bi and t_bi:
        bi_hits = len(c_bi & t_bi)
        score += 2.6 * bi_hits
    ch_hits = len(c_ch & t_ch)
    score += 0.35 * ch_hits
    # Normalize mildly against very long chapter corpora so short accurate nodes still stand out
    denom = max(1.0, math.sqrt(len(t_ch) / 8.0))
    return score / denom


def _align_groups_to_clauses(
    group_texts: list[str],
    group_weights: list[float],
    clauses: list[dict],
    window_start: float,
    window_end: float,
) -> list[tuple[float, float, list[dict]]]:
    """Monotonically align K ordered outline groups (chapters or sub-branches) to real spoken clauses."""
    k = len(group_texts)
    if k == 0:
        return []
    win_span = max(0.8, window_end - window_start)
    win_clauses = [cl for cl in clauses if cl["end"] > window_start + 0.05 and cl["start"] < window_end - 0.05]
    m = len(win_clauses)

    # Fallback weighted allocation when clauses are fewer than groups
    if m < k:
        w_sum = sum(max(1.0, w) for w in group_weights) or float(k)
        out: list[tuple[float, float, list[dict]]] = []
        cur = window_start
        for i in range(k):
            seg = win_span * (max(1.0, group_weights[i]) / w_sum)
            nxt = window_end if i == k - 1 else min(window_end, cur + seg)
            seg_cls = [cl for cl in win_clauses if cl["start"] >= cur - 0.05 and cl["start"] < nxt]
            out.append((cur, nxt, seg_cls))
            cur = nxt
        return out

    # Score matrix S[g][j] = semantic affinity between group g and clause j + mild monotonic position prior
    w_sum = sum(max(1.0, w) for w in group_weights) or float(k)
    expected_centers: list[float] = []
    acc = 0.0
    for w in group_weights:
        ww = max(1.0, w)
        expected_centers.append((acc + ww * 0.5) / w_sum)
        acc += ww

    scores: list[list[float]] = []
    for g in range(k):
        row = []
        for j, cl in enumerate(win_clauses):
            pos_frac = (j + 0.5) / m
            prior = max(0.0, 1.0 - abs(pos_frac - expected_centers[g]) * 1.4) * 0.9
            row.append(_text_overlap_score(cl["text"], group_texts[g]) + prior)
        scores.append(row)

    # Monotonic DP partitioning clauses[0..m-1] into k contiguous non-empty spans
    neg_inf = -1e18
    dp = [[neg_inf] * (m + 1) for _ in range(k + 1)]
    parent = [[0] * (m + 1) for _ in range(k + 1)]
    dp[0][0] = 0.0
    prefix = [[0.0] * (m + 1) for _ in range(k)]
    for g in range(k):
        for j in range(m):
            prefix[g][j + 1] = prefix[g][j] + scores[g][j]

    for g in range(1, k + 1):
        for end_j in range(g, m - (k - g) + 1):
            best_val = neg_inf
            best_prev = g - 1
            for start_j in range(g - 1, end_j):
                val = dp[g - 1][start_j] + (prefix[g - 1][end_j] - prefix[g - 1][start_j])
                if val > best_val:
                    best_val = val
                    best_prev = start_j
            dp[g][end_j] = best_val
            parent[g][end_j] = best_prev

    bounds: list[tuple[int, int]] = []
    cur_end = m
    for g in range(k, 0, -1):
        st_j = parent[g][cur_end]
        bounds.append((st_j, cur_end))
        cur_end = st_j
    bounds.reverse()

    aligned: list[tuple[float, float, list[dict]]] = []
    for g, (a, b) in enumerate(bounds):
        seg_cls = win_clauses[a:b]
        t_start = window_start if g == 0 else max(window_start, seg_cls[0]["start"] - 0.18)
        t_end = window_end if g == k - 1 else min(window_end, win_clauses[b]["start"] - 0.18 if b < m else window_end)
        if t_end <= t_start + 0.6:
            t_end = min(window_end, t_start + 0.6)
        aligned.append((t_start, t_end, seg_cls))
    return aligned


def _complete_short_phrase(text: str, *, max_len: int = 8) -> str:
    """Return ONLY a complete semantic short phrase (2..max_len chars). NEVER hard-slice mid-word!"""
    s = _strip_inline_markdown(text)
    s = re.sub(r"^[一二三四五六七八九十\d]+[、.．:：\s]+", "", s).strip()
    s = s.strip("，,。！？!?;；：:、—-（）()\"“”'‘’ ")
    if not s:
        return ""
    if 2 <= len(s) <= max_len:
        return s
    # Prefer a complete sub-clause split at natural punctuation
    for sep in ("：", ":", "，", ",", "；", ";", "、", "—", " "):
        if sep in s:
            parts = [p.strip("，,。！？!?;；：:、 ") for p in s.split(sep)]
            complete = [p for p in parts if 2 <= len(p) <= max_len]
            if complete:
                # Prefer a clause containing a concrete number/unit if available
                with_num = [p for p in complete if re.search(r"\d", p)]
                return with_num[0] if with_num else complete[0]
    # Otherwise extract a complete numeric+unit phrase (e.g. '最高108%', '额外80%', '50万保额', '30岁前')
    m_num = re.search(
        r"(?:最高|最低|定额|额外|合计|保额|给付|上限|保费|分)?\d+(?:\.\d+)?\s*(?:万|亿|元|块|天|年|岁前?|周岁|倍|%|成|层|步|项|种|笔)",
        s,
    )
    if m_num and 2 <= len(m_num.group(0)) <= max_len:
        return m_num.group(0)
    # Never slice a longer phrase into half-cut gibberish like '特定疾病移' or '这笔不只针'
    return ""


def _pick_contextual_sticky(node_text: str, clause_text: str, is_last_chapter: bool) -> str:
    """Produce a complete, content-grounded sticky note; returns '' if no clean short phrase fits."""
    for src in (node_text, clause_text):
        phrase = _complete_short_phrase(str(src or ""), max_len=8)
        if len(phrase) >= 2:
            return phrase
    return "记住结论" if is_last_chapter else ""


def build_storyboard_from_layout(
    layout: dict,
    timing: dict,
    *,
    ai_plan: dict | None = None,
    owner_persona: dict | None = None,
    prompt: str = "",
    markmap_style: str = "rich",
    badge_enabled: bool | None = None,
    allow_rule_fallback: bool = True,
) -> dict:
    """Build a speech-synced, collision-free Markmap storyboard aligned directly to timing.json."""
    nodes = layout.get("nodes") or []
    total = float(timing.get("total") or 6.0)
    if ai_plan and isinstance(ai_plan.get("shots"), list) and ai_plan["shots"]:
        solved_ai = _sanitize_and_solve_storyboard(
            ai_plan,
            layout,
            timing,
            owner_persona=owner_persona,
            prompt=prompt,
            markmap_style=markmap_style,
            badge_enabled=badge_enabled,
        )
        min_expected = 2 if total >= 6.0 and len(nodes) >= 4 else 0
        if len(solved_ai.get("strokes") or []) >= min_expected:
            return solved_ai
    if not allow_rule_fallback:
        raise RuntimeError("思维导图 AI 导演分镜校验未通过，且当前已禁止静默降级为规则模式，请重试或检查模型配置")

    chapters = [n["i"] for n in nodes if n.get("depth") == 1]
    if not chapters and len(nodes) > 1:
        chapters = [1]

    shots: list[dict] = [{"at": {"t": 0.0}, "fit": "all", "dur": 0.0}]
    strokes: list[dict] = []
    if not chapters:
        return _sanitize_and_solve_storyboard(
            {"shots": shots, "strokes": strokes},
            layout,
            timing,
            owner_persona=owner_persona,
            prompt=prompt,
            markmap_style=markmap_style,
            badge_enabled=badge_enabled,
        )

    clauses = _flatten_timing_clauses(timing)
    # Determine natural intro/outro panorama windows grounded in actual spoken sentences
    if clauses and total >= 8.0:
        first_end = clauses[0]["end"]
        intro_hold = min(2.4, max(0.85, min(first_end, total * 0.10)))
        outro_hold = min(2.0, max(1.15, total * 0.06))
    else:
        intro_hold = min(1.3, max(0.65, total * 0.12))
        outro_hold = min(1.5, max(0.95, total * 0.14))
    body_start = intro_hold
    body_end = max(body_start + 1.5, total - outro_hold)

    # Opening highlight on root title right as narration begins
    if nodes:
        root_kw = _pick_kw(nodes[0].get("text", ""))
        strokes.append({
            "kind": "highlight",
            "targets": [0],
            **({"kw": root_kw} if root_kw else {}),
            "at": {"t": round(min(0.22, intro_hold * 0.25), 3)},
            "dur": round(min(0.72, max(0.4, intro_hold - 0.35)), 2),
        })

    # Align each chapter monotonically to its TRUE spoken clauses in timing.json!
    ch_subtrees = [_subtree_indices(nodes, cid) for cid in chapters]
    ch_texts = [" ".join(str(nodes[i].get("text") or "") for i in sub) for sub in ch_subtrees]
    ch_weights = [float(max(1, len([i for i in sub if not (nodes[i].get("children") or [])]))) for sub in ch_subtrees]
    aligned_chapters = _align_groups_to_clauses(ch_texts, ch_weights, clauses, body_start, body_end)

    neg_re = re.compile(r"不赔|拒保|免责|坑|误区|错|别|不要|警惕|风险|无效|套路|亏|踩雷|白花|盲目")
    strike_re = re.compile(r"误区|以为|错|别|不要|盲目|随便|白花|以为能|全赔|合并买")
    pos_re = re.compile(r"正确|建议|推荐|达标|必看|首选|稳|提升|翻倍|省钱|保障|保证续保|分开|独立|划算")
    star_re = re.compile(r"核心|关键|重点|结论|总结|原则|前提|第一|底线|本质|最重要")
    cause_re = re.compile(r"所以|因此|导致|结果|决定|对应|从而|意味着|换句话说|等于")

    # Estimate narrator speech pace (chars/sec) to keep stroke speed tightly matched to audio speed
    total_spoken_chars = sum(len(cl["text"]) for cl in clauses) or 1
    avg_cps = total_spoken_chars / max(1.0, total)
    # Fast narrator (>5.5 chars/s) -> snappier strokes; slower narrator (<3.8 chars/s) -> gentler strokes
    pace_scale = max(0.72, min(1.15, 4.6 / max(2.5, avg_cps)))

    circle_budget = max(2, int(round(total / 10.5)))
    circles_used = 0
    sticky_budget = max(2, min(5, len(chapters)))
    stickies_used = 0
    brace_budget = max(1, min(4, len(chapters)))
    braces_used = 0
    arrow_budget = max(1, min(4, len(chapters)))
    arrows_used = 0
    label_budget = max(2, min(5, len(chapters)))
    labels_used = 0
    last_kind = "highlight"
    numbered_nodes: set[int] = set()
    numbered_digits_by_parent: dict[int, set[int]] = {}
    # Insert one mid-video panoramic overview shot for longer multi-chapter explainers
    mid_pan_after = (len(chapters) // 2 - 1) if (total >= 24.0 and len(chapters) >= 4) else -1

    def _schedule_strokes_for_segment(
        seg_fit: list[int],
        seg_start: float,
        seg_end: float,
        seg_clauses: list[dict],
        *,
        ch_idx: int,
        c_pos: int,
        is_last_ch: bool,
    ) -> None:
        nonlocal circles_used, stickies_used, braces_used, arrows_used, labels_used, last_kind
        seg_dur = seg_end - seg_start
        if seg_dur < 1.1:
            return
        candidates = [i for i in seg_fit if i != 0]
        leaves = [i for i in candidates if i != ch_idx and not (nodes[i].get("children") or [])]
        mid_nodes = [i for i in candidates if i != ch_idx and (nodes[i].get("children") or [])]
        pool = leaves or mid_nodes or [ch_idx]

        # Build anchor slots directly from real spoken clauses in this camera window!
        # Target ~1 lively stroke every 1.9-2.8s (matching SKILL.md 64.5s -> ~26-32 strokes)
        min_gap = max(1.45, min(2.35, 1.95 * pace_scale))
        anchor_slots: list[tuple[float, float, str]] = []
        cursor_t = seg_start + 0.55
        if seg_clauses:
            for cl in seg_clauses:
                st_t = max(cursor_t, cl["start"] + 0.06)
                if st_t > seg_end - 0.55:
                    break
                if anchor_slots and st_t - anchor_slots[-1][0] < min_gap:
                    continue
                cl_span = max(0.55, min(cl["dur"], seg_end - st_t - 0.15))
                anchor_slots.append((st_t, cl_span, cl["text"]))
                cursor_t = st_t + min_gap
        # If clauses were sparse (e.g. long unbroken caption), fill evenly inside the segment
        if not anchor_slots and seg_dur >= 1.4:
            est_n = max(1, min(len(pool) + 1, int(seg_dur // max(2.2, min_gap + 0.4))))
            step = (seg_dur - 0.75) / max(1, est_n)
            for k_i in range(est_n):
                at_t = seg_start + 0.52 + k_i * step
                if at_t < seg_end - 0.5:
                    anchor_slots.append((at_t, min(1.4, step * 0.7), ""))

        visited_nodes: list[int] = []
        # Detect sibling groups of >= 3 leaves under the same parent for `num` (① ② ③) sequencing
        siblings_by_parent: dict[int, list[int]] = {}
        for nid in pool:
            par = int(nodes[nid].get("parent", -1))
            if par not in siblings_by_parent:
                if 0 <= par < len(nodes):
                    raw_children = [
                        int(cid) for cid in (nodes[par].get("children") or [])
                        if 0 <= int(cid) < len(nodes) and not (nodes[int(cid)].get("children") or [])
                    ]
                    if raw_children:
                        siblings_by_parent[par] = raw_children
                        continue
                siblings_by_parent[par] = []
            if nid not in siblings_by_parent[par]:
                siblings_by_parent[par].append(nid)

        for slot_i, (at_t, cl_span, cl_txt) in enumerate(anchor_slots):
            # Pick the node inside this shot that best matches the spoken clause, preferring unvisited nodes in reading order
            best_nid = pool[slot_i % len(pool)]
            best_sc = -1.0
            for idx_in_pool, cand_nid in enumerate(pool):
                ntxt = str(nodes[cand_nid].get("text") or "")
                sc = _text_overlap_score(cl_txt, ntxt) if cl_txt else 0.0
                if cand_nid not in visited_nodes:
                    sc += 1.2
                # Slight forward reading-order bias
                expected_idx = (slot_i / max(1, len(anchor_slots))) * max(1, len(pool) - 1)
                sc += max(0.0, 0.45 - 0.12 * abs(idx_in_pool - expected_idx))
                if sc > best_sc:
                    best_sc = sc
                    best_nid = cand_nid

            prev_nid = visited_nodes[-1] if visited_nodes else None
            visited_nodes.append(best_nid)
            ntxt = str(nodes[best_nid].get("text") or "")
            combined_txt = f"{ntxt} {cl_txt}"
            kw = _pick_kw(ntxt)
            par_id = int(nodes[best_nid].get("parent", -1))
            sibs = siblings_by_parent.get(par_id, [])
            wing = _node_wing(nodes, best_nid)
            outer_side = "left" if wing == "left" else "right"

            # Choose semantically fitting stroke from ALL 10 primitives, never repeating last_kind consecutively
            stroke: dict | None = None

            # 1) Numbered sequence ① ② ③ strictly in contiguous order starting from ① (never orphan ②/③!)
            used_digits = numbered_digits_by_parent.get(par_id, set())
            next_needed_digit = len(used_digits) + 1
            if (
                len(sibs) >= 3
                and next_needed_digit <= 3
                and best_nid == sibs[next_needed_digit - 1]
                and best_nid not in numbered_nodes
                and last_kind != "num"
            ):
                numbered_nodes.add(best_nid)
                numbered_digits_by_parent.setdefault(par_id, set()).add(next_needed_digit)
                stroke = {"kind": "num", "targets": [best_nid], "digit": str(next_needed_digit), "at": {"t": round(at_t, 3)}}
            # 2) Strike-through for explicit misconceptions
            elif strike_re.search(combined_txt) and last_kind != "strike":
                stroke = {"kind": "strike", "targets": [best_nid], **({"kw": kw} if kw else {}), "at": {"t": round(at_t, 3)}}
            # 3) Red cross ✗ for exclusions / risks / rejections
            elif neg_re.search(combined_txt) and last_kind != "mark_cross":
                stroke = {"kind": "mark", "shape": "cross", "targets": [best_nid], "at": {"t": round(at_t, 3)}}
            # 4) Causal curved arrow between two cards inside the same shot
            elif (
                arrows_used < arrow_budget
                and prev_nid is not None
                and prev_nid != best_nid
                and prev_nid > 0
                and best_nid > 0
                and last_kind != "arrow"
                and (cause_re.search(cl_txt) or (slot_i == len(anchor_slots) - 1 and len(pool) >= 2))
            ):
                arrows_used += 1
                stroke = {"kind": "arrow", "from": prev_nid, "to": best_nid, "at": {"t": round(at_t, 3)}}
            # 5) Brace grouping 2-3 sibling cards (only if no `num` on this parent & complete phrase exists!)
            elif (
                braces_used < brace_budget
                and len(sibs) >= 2
                and not numbered_digits_by_parent.get(par_id)
                and slot_i >= 1
                and slot_i == len(anchor_slots) - 1
                and last_kind != "brace"
            ):
                par_txt = str(nodes[par_id].get("text") or "") if 0 <= par_id < len(nodes) else ""
                brace_lbl = _complete_short_phrase(par_txt, max_len=7) or _complete_short_phrase(ntxt, max_len=7)
                if brace_lbl:
                    braces_used += 1
                    stroke = {
                        "kind": "brace",
                        "targets": sorted(sibs[:min(3, len(sibs))]),
                        "side": outer_side,
                        "text": brace_lbl,
                        "size": 19,
                        "at": {"t": round(at_t, 3)},
                    }
            # 6) Red keyword circle for concrete digits / core concepts (kept disciplined per SKILL.md)
            elif circles_used < circle_budget and re.search(r"\d", ntxt) and last_kind != "circle":
                circles_used += 1
                stroke = {"kind": "circle", "targets": [best_nid], **({"kw": kw} if kw else {}), "at": {"t": round(at_t, 3)}}
            # 7) Gold star ★ for core conclusions / key principles
            elif star_re.search(combined_txt) and last_kind != "mark_star":
                stroke = {"kind": "mark", "shape": "star", "targets": [best_nid], "at": {"t": round(at_t, 3)}}
            # 8) Green check ✓ for positive recommendations
            elif pos_re.search(combined_txt) and last_kind != "mark_check":
                stroke = {"kind": "mark", "shape": "check", "targets": [best_nid], "at": {"t": round(at_t, 3)}}
            # 9) Contextual sticky note on chapter climax / final takeaway (only complete phrase!)
            elif stickies_used < sticky_budget and (slot_i == len(anchor_slots) - 1 or is_last_ch) and last_kind != "sticky":
                sticky_txt = _pick_contextual_sticky(ntxt, cl_txt, is_last_ch)
                if sticky_txt:
                    stickies_used += 1
                    stroke = {
                        "kind": "sticky",
                        "targets": [best_nid],
                        "text": sticky_txt,
                        "place": outer_side,
                        "size": 20,
                        "at": {"t": round(at_t, 3)},
                    }
            # 10) Handwritten red label annotation for concise complete emphasis (never mid-word truncated!)
            elif labels_used < label_budget and slot_i % 3 == 2 and last_kind != "label":
                lbl_txt = _complete_short_phrase(ntxt, max_len=7) or _complete_short_phrase(cl_txt, max_len=7)
                if lbl_txt:
                    labels_used += 1
                    stroke = {
                        "kind": "label",
                        "targets": [best_nid],
                        "text": lbl_txt,
                        "place": outer_side,
                        "size": 19,
                        "at": {"t": round(at_t, 3)},
                    }
            if stroke is None:
                # Cycle cleanly across underline / highlight / circle / star / check so actions never stagnate
                palette_cycle = [
                    "underline",
                    "highlight",
                    "circle" if circles_used < circle_budget else "mark_star",
                    "mark_check",
                ]
                chosen = next((k for k in palette_cycle if k != last_kind), "underline")
                if chosen == "circle":
                    circles_used += 1
                    stroke = {"kind": "circle", "targets": [best_nid], **({"kw": kw} if kw else {}), "at": {"t": round(at_t, 3)}}
                elif chosen == "highlight":
                    stroke = {"kind": "highlight", "targets": [best_nid], **({"kw": kw} if kw else {}), "at": {"t": round(at_t, 3)}}
                elif chosen == "mark_star":
                    stroke = {"kind": "mark", "shape": "star", "targets": [best_nid], "at": {"t": round(at_t, 3)}}
                elif chosen == "mark_check":
                    stroke = {"kind": "mark", "shape": "check", "targets": [best_nid], "at": {"t": round(at_t, 3)}}
                else:
                    stroke = {"kind": "underline", "targets": [best_nid], **({"kw": kw} if kw else {}), "at": {"t": round(at_t, 3)}}

            if stroke:
                # Match stroke draw speed directly to spoken clause duration & narrator pace
                est = _estimate_stroke_dur(stroke) * pace_scale
                clause_cap = max(0.38, min(1.35, cl_span * 0.78))
                stroke["dur"] = round(max(0.34, min(est, clause_cap)), 2)
                strokes.append(stroke)
                last_kind = f"mark_{stroke['shape']}" if stroke["kind"] == "mark" else stroke["kind"]

    for c_pos, ch_idx in enumerate(chapters):
        sub_ids = ch_subtrees[c_pos]
        ch_start, ch_end, ch_clauses = aligned_chapters[c_pos]
        ch_dur = ch_end - ch_start
        is_last_ch = c_pos == len(chapters) - 1

        # For longer chapters with 2+ sub-branches, add dynamic sub-branch close-up shots!
        sub_groups = [
            int(gid)
            for gid in (nodes[ch_idx].get("children") or [])
            if 0 <= int(gid) < len(nodes) and len(_subtree_indices(nodes, int(gid))) >= 2
        ]
        if ch_dur >= 9.5 and len(sub_groups) >= 2:
            # Brief chapter overview shot -> focused sub-branch shots aligned to speech
            ov_dur = min(2.6, max(1.6, ch_dur * 0.20))
            ov_end = ch_start + ov_dur
            shots.append({
                "at": {"t": round(ch_start, 3)},
                "fit": sub_ids,
                "dur": round(0.82 * pace_scale, 2),
            })
            # Highlight chapter title card during chapter overview
            ch_kw = _pick_kw(str(nodes[ch_idx].get("text") or ""))
            strokes.append({
                "kind": "underline",
                "targets": [ch_idx],
                **({"kw": ch_kw} if ch_kw else {}),
                "at": {"t": round(ch_start + 0.45, 3)},
                "dur": round(min(0.75, max(0.4, ov_dur - 0.65)), 2),
            })
            last_kind = "underline"

            sg_subtrees = [_subtree_indices(nodes, gid) for gid in sub_groups]
            sg_texts = [" ".join(str(nodes[i].get("text") or "") for i in sg) for sg in sg_subtrees]
            sg_weights = [float(max(1, len(sg))) for sg in sg_subtrees]
            aligned_sg = _align_groups_to_clauses(sg_texts, sg_weights, ch_clauses, ov_end, ch_end)
            for sg_idx, (sg_start, sg_end, sg_cls) in enumerate(aligned_sg):
                fit_ids = sorted({ch_idx, *sg_subtrees[sg_idx]})
                shots.append({
                    "at": {"t": round(sg_start, 3)},
                    "fit": fit_ids,
                    "dur": round(0.78 * pace_scale, 2),
                })
                _schedule_strokes_for_segment(
                    fit_ids,
                    sg_start,
                    sg_end,
                    sg_cls,
                    ch_idx=ch_idx,
                    c_pos=c_pos,
                    is_last_ch=is_last_ch and sg_idx == len(aligned_sg) - 1,
                )
        else:
            shots.append({
                "at": {"t": round(ch_start, 3)},
                "fit": sub_ids,
                "dur": round((0.78 if total < 12 else 0.88) * pace_scale, 2),
            })
            _schedule_strokes_for_segment(
                sub_ids,
                ch_start,
                ch_end,
                ch_clauses,
                ch_idx=ch_idx,
                c_pos=c_pos,
                is_last_ch=is_last_ch,
            )

        # Mid-video panoramic recap between chapter halves (per SKILL.md v4 rhythm)
        if c_pos == mid_pan_after and c_pos + 1 < len(chapters):
            next_ch_start = aligned_chapters[c_pos + 1][0]
            recap_t = max(ch_end - 1.5, ch_start + 1.5)
            if next_ch_start - recap_t >= 1.25:
                shots.append({"at": {"t": round(recap_t, 3)}, "fit": "all", "dur": 0.88})

    shots.append({"at": {"t": round(max(0.5, total - outro_hold), 3)}, "fit": "all", "dur": 1.0})
    return _sanitize_and_solve_storyboard(
        {"shots": shots, "strokes": strokes},
        layout,
        timing,
        owner_persona=owner_persona,
        prompt=prompt,
        markmap_style=markmap_style,
        badge_enabled=badge_enabled,
    )


def parse_timeline_warnings(stdout: str) -> tuple[int, list[str]]:
    """Parse `build_timeline.mjs` output for exact `warnings` count and `[WARN ...]` lines."""
    warn_lines = [ln.strip() for ln in str(stdout or "").splitlines() if "[WARN" in ln]
    m = re.search(r"\bwarnings\s+(\d+)\b", str(stdout or ""))
    count = int(m.group(1)) if m else len(warn_lines)
    return max(count, len(warn_lines)), warn_lines


def _repair_storyboard_for_zero_warnings(storyboard: dict, timeline: dict) -> dict:
    """Tighten any stroke durations that caused `[WARN 重叠]` or `[WARN 跨镜头]` in build_timeline.mjs."""
    tl_shots = timeline.get("shots") or []
    tl_strokes = timeline.get("strokes") or []
    sb_strokes = list(storyboard.get("strokes") or [])
    if len(tl_strokes) != len(sb_strokes):
        # Fallback: mildly shrink all durations by 12%
        out = dict(storyboard)
        out["strokes"] = [
            {**st, "dur": round(max(0.28, float(st.get("dur") or 0.7) * 0.85), 2)}
            for st in sb_strokes
        ]
        return out

    kept: list[dict] = []
    prev_t1 = 0.0
    for idx, (sb_st, tl_st) in enumerate(zip(sb_strokes, tl_strokes)):
        t0 = float(tl_st.get("t0") or 0.0)
        t1 = float(tl_st.get("t1") or (t0 + 0.5))
        if t0 < prev_t1 + 0.04:
            t0 = round(prev_t1 + 0.04, 3)
        shot_idx = 0
        for si, sh in enumerate(tl_shots):
            if float(sh.get("t0") or 0.0) <= t0 + 1e-4:
                shot_idx = si
        next_shot_t = float(tl_shots[shot_idx + 1]["t0"]) if shot_idx + 1 < len(tl_shots) else 1e9
        max_dur = min(t1 - float(tl_st.get("t0") or 0.0), next_shot_t - t0 - 0.08)
        if max_dur < 0.28:
            continue
        fixed = dict(sb_st)
        fixed["at"] = {"t": round(t0, 3)}
        fixed["dur"] = round(max(0.28, min(float(fixed.get("dur") or max_dur), max_dur)), 2)
        prev_t1 = t0 + fixed["dur"]
        kept.append(fixed)
    return {**storyboard, "strokes": kept}


def build_markmap_timeline_with_zero_warnings(
    storyboard: dict,
    video_dir: Path,
    tools_dir: Path,
    node_cli: list[str],
    env: dict,
    *,
    max_attempts: int = 3,
) -> tuple[dict, dict, int, list[str]]:
    """Run `build_timeline.mjs` and strictly enforce `warnings == 0` (auto-tightening up to 2 passes)."""
    cur_sb = storyboard
    last_warn = 0
    last_lines: list[str] = []
    timeline: dict = {}
    for attempt in range(max_attempts):
        (video_dir / "storyboard.json").write_text(json.dumps(cur_sb, ensure_ascii=False, indent=2), encoding="utf-8")
        tl_res = subprocess.run([*node_cli, "build_timeline.mjs"], cwd=tools_dir, env=env, capture_output=True, text=True, timeout=60)
        if tl_res.returncode != 0 or not (video_dir / "timeline.json").is_file():
            raise RuntimeError(f"Markmap 时间轴生成失败：{(tl_res.stderr or tl_res.stdout).strip()[-400:]}")
        timeline = json.loads((video_dir / "timeline.json").read_text(encoding="utf-8"))
        last_warn, last_lines = parse_timeline_warnings((tl_res.stdout or "") + "\n" + (tl_res.stderr or ""))
        if last_warn == 0:
            return cur_sb, timeline, 0, []
        if attempt + 1 < max_attempts:
            cur_sb = _repair_storyboard_for_zero_warnings(cur_sb, timeline)
    raise RuntimeError(f"Markmap 时间轴校验存在 {last_warn} 条警告未清零：{' ; '.join(last_lines[:4])}")


def select_preview_timestamps(timeline: dict, *, max_frames: int = 7) -> list[float]:
    """Pick representative keyframe timestamps (opening panorama, mid-chapter strokes, closing panorama)."""
    dur = float((timeline.get("meta") or {}).get("videoDuration") or 6.0)
    shots = timeline.get("shots") or []
    strokes = timeline.get("strokes") or []
    pts: list[float] = [round(min(0.45, max(0.1, dur * 0.05)), 2)]
    # Pick mid-to-late moments inside content shots right after strokes finish drawing
    inner_shots = shots[1:-1] if len(shots) >= 3 else shots[1:]
    if inner_shots:
        slots = max(1, max_frames - 2)
        step = max(1.0, len(inner_shots) / float(slots))
        for k in range(min(slots, len(inner_shots))):
            sh_i = min(len(inner_shots) - 1, int(round(k * step)))
            sh = inner_shots[sh_i]
            t0 = float(sh.get("t0") or 0.0)
            nxt = float(shots[shots.index(sh) + 1].get("t0") or dur) if shots.index(sh) + 1 < len(shots) else dur
            # Prefer a moment right after the last stroke inside this shot settles
            shot_strokes = [s for s in strokes if t0 <= float(s.get("t0") or 0.0) < nxt]
            if shot_strokes:
                pick = min(nxt - 0.15, float(shot_strokes[-1].get("t1") or (t0 + 0.8)) + 0.08)
            else:
                pick = t0 + (nxt - t0) * 0.65
            pick = round(max(0.2, min(dur - 0.3, pick)), 2)
            if all(abs(pick - p) >= 0.4 for p in pts):
                pts.append(pick)
    # Closing annotated panorama
    end_t = round(max(0.3, dur - 0.45), 2)
    if all(abs(end_t - p) >= 0.3 for p in pts):
        pts.append(end_t)
    return sorted(pts)[:max_frames]


def capture_markmap_preview_frames(
    proj: Path,
    tools_dir: Path,
    node_cli: list[str],
    env: dict,
    timeline: dict,
    *,
    max_frames: int = 7,
) -> list[dict]:
    """Run official `preview.mjs` on representative timestamps and verify each PNG is valid and non-blank."""
    from PIL import Image
    import numpy as np

    qa_dir = proj / "video" / "qa"
    shutil.rmtree(qa_dir, ignore_errors=True)
    qa_dir.mkdir(parents=True, exist_ok=True)
    times = select_preview_timestamps(timeline, max_frames=max_frames)
    if not times:
        return []
    cmd = [*node_cli, "preview.mjs", *[f"{t:.2f}" for t in times]]
    res = subprocess.run(cmd, cwd=tools_dir, env=env, capture_output=True, text=True, timeout=120)
    if res.returncode != 0:
        raise RuntimeError(f"Markmap 关键帧抽检（preview.mjs）失败：{(res.stderr or res.stdout).strip()[-400:]}")
    frames: list[dict] = []
    for t in times:
        fn = qa_dir / f"t_{t:05.2f}.png"
        if not fn.is_file():
            # Also scan matching filename in case JS padding differs slightly
            matches = sorted(qa_dir.glob(f"t_*{t:.2f}*.png"))
            fn = matches[0] if matches else fn
        if not fn.is_file():
            continue
        with Image.open(fn) as im:
            w, h = im.size
            arr = np.asarray(im.convert("L"), dtype=np.float32)
            mean_luma = round(float(arr.mean()), 1)
            std_luma = round(float(arr.std()), 1)
        if mean_luma < 8.0 or std_luma < 1.5:
            raise RuntimeError(f"Markmap 关键帧抽检异常（t={t:.2f}s 画面黑屏或空白：luma={mean_luma}, std={std_luma}）")
        frames.append({
            "time": t,
            "path": str(fn),
            "width": w,
            "height": h,
            "mean_luma": mean_luma,
            "std_luma": std_luma,
        })
    if not frames:
        raise RuntimeError("Markmap 关键帧抽检未生成任何预览帧")
    return frames


def build_markmap_player_and_preview(
    work: Path,
    layout: dict,
    timing: dict,
    *,
    ai_plan: dict | None = None,
    owner_persona: dict | None = None,
    prompt: str = "",
    markmap_style: str = "clean",
    badge_enabled: bool | None = None,
    allow_rule_fallback: bool = True,
    max_preview_frames: int = 7,
) -> tuple[dict, dict, list[dict]]:
    """Solve storyboard -> enforce `warnings == 0` timeline -> build player.html -> extract `preview.mjs` QA frames."""
    settings = runtime_settings()
    if not settings:
        raise RuntimeError("思维导图视频运行环境未就绪")
    _rt_root, node_cli, browser_path, _markmap_bin = settings
    ffmpeg_path = find_tool("ffmpeg")
    ffprobe_path = find_tool("ffprobe")
    if not ffmpeg_path or not ffprobe_path:
        raise RuntimeError("缺少 FFmpeg 或 FFprobe 运行环境")

    work = Path(work).resolve()
    proj = work / "markmap-project"
    tools_dir = proj / "tools"
    video_dir = proj / "video"
    env = {
        **safe_environment(),
        "MARKMAP_BROWSER_PATH": str(browser_path),
        "MARKMAP_FFMPEG_PATH": str(ffmpeg_path),
        "MARKMAP_FFPROBE_PATH": str(ffprobe_path),
    }

    storyboard = build_storyboard_from_layout(
        layout,
        timing,
        ai_plan=ai_plan,
        owner_persona=owner_persona,
        prompt=prompt,
        markmap_style=markmap_style,
        badge_enabled=badge_enabled,
        allow_rule_fallback=allow_rule_fallback,
    )
    storyboard, timeline, warn_cnt, _ = build_markmap_timeline_with_zero_warnings(
        storyboard, video_dir, tools_dir, node_cli, env,
    )
    assert warn_cnt == 0
    (work / "markmap_storyboard_plan.json").write_text(json.dumps(storyboard, ensure_ascii=False, indent=2), encoding="utf-8")

    bp_res = subprocess.run([*node_cli, "build_player.mjs"], cwd=tools_dir, env=env, capture_output=True, text=True, timeout=60)
    if bp_res.returncode != 0 or not (video_dir / "player.html").is_file():
        raise RuntimeError(f"Markmap 播放器构建失败：{(bp_res.stderr or bp_res.stdout).strip()[-400:]}")

    frames = capture_markmap_preview_frames(proj, tools_dir, node_cli, env, timeline, max_frames=max_preview_frames)
    return storyboard, timeline, frames


def prepare_markmap_stage(
    work: Path,
    *,
    title: str,
    body: str,
    captions: list,
    use_whisper: bool | None = None,
    allow_rule_fallback: bool = True,
) -> tuple[dict, dict, str]:
    """Run timing (with Whisper alignment) + @markmap/cli + measure.mjs so AI Director can author storyboard.json."""
    settings = runtime_settings()
    if not settings:
        raise RuntimeError("思维导图视频运行环境未就绪，请等待系统自动补齐或检查 Markmap 运行环境")
    rt_root, node_cli, browser_path, markmap_bin = settings

    work = Path(work).resolve()
    narration_wav = work / "narration.wav"
    if not narration_wav.is_file():
        raise RuntimeError("缺少配音文件 narration.wav")

    proj = work / "markmap-project"
    shutil.rmtree(proj, ignore_errors=True)
    tools_dir = proj / "tools"
    video_dir = proj / "video"
    dist_dir = proj / "dist"
    audio_dir = proj / "assets" / "audio"
    for d in (tools_dir, video_dir, dist_dir, audio_dir):
        d.mkdir(parents=True, exist_ok=True)

    for src_file in (SOURCES / "scripts").iterdir():
        if src_file.is_file():
            shutil.copy2(src_file, tools_dir / src_file.name)
    shutil.copy2(SOURCES / "scripts" / "player_core.js", video_dir / "player_core.js")
    nm_link = tools_dir / "node_modules"
    if nm_link.exists() or nm_link.is_symlink():
        nm_link.unlink()
    os.symlink(rt_root / "node_modules", nm_link)

    timing = captions_to_timing(captions, narration_wav, video_dir, audio_dir, work_dir=work, use_whisper=use_whisper)

    font_css = _build_local_font_css()
    if font_css:
        (video_dir / "fonts.css").write_text(font_css, encoding="utf-8")

    outline_file = work / "markmap_outline.md"
    if outline_file.is_file() and outline_file.read_text(encoding="utf-8").strip():
        outline_md = sanitize_outline_md(outline_file.read_text(encoding="utf-8"), fallback_title=title or "")
        outline_source = "ai_markmap_outline"
    else:
        if not allow_rule_fallback:
            raise RuntimeError("缺少有效思维导图大纲")
        outline_md = build_default_outline(title or "", body or "", captions)
        outline_source = "rule_markmap_outline"
    (proj / "outline.md").write_text(outline_md, encoding="utf-8")

    ffmpeg_path = find_tool("ffmpeg")
    ffprobe_path = find_tool("ffprobe")
    if not ffmpeg_path or not ffprobe_path:
        raise RuntimeError("缺少 FFmpeg 或 FFprobe 运行环境")

    env = {
        **safe_environment(),
        "MARKMAP_BROWSER_PATH": str(browser_path),
        "MARKMAP_FFMPEG_PATH": str(ffmpeg_path),
        "MARKMAP_FFPROBE_PATH": str(ffprobe_path),
    }

    markmap_cmd = [*node_cli, str(markmap_bin), str(proj / "outline.md"), "-o", str(dist_dir / "mindmap.html"), "--no-open"]
    mm_res = subprocess.run(markmap_cmd, cwd=tools_dir, env=env, capture_output=True, text=True, timeout=90)
    if mm_res.returncode != 0 or not (dist_dir / "mindmap.html").is_file():
        raise RuntimeError(f"Markmap HTML 生成失败：{(mm_res.stderr or mm_res.stdout).strip()[-400:]}")

    meas_res = subprocess.run([*node_cli, "measure.mjs"], cwd=tools_dir, env=env, capture_output=True, text=True, timeout=90)
    if meas_res.returncode != 0 or not (video_dir / "layout.json").is_file():
        if allow_rule_fallback and outline_source == "ai_markmap_outline":
            outline_md = build_default_outline(title or "", body or "", captions)
            outline_source = "rule_markmap_outline_fallback"
            (proj / "outline.md").write_text(outline_md, encoding="utf-8")
            subprocess.run(markmap_cmd, cwd=tools_dir, env=env, check=True, capture_output=True, text=True, timeout=90)
            meas_res = subprocess.run([*node_cli, "measure.mjs"], cwd=tools_dir, env=env, capture_output=True, text=True, timeout=90)
        if meas_res.returncode != 0 or not (video_dir / "layout.json").is_file():
            raise RuntimeError(f"Markmap 节点测量失败：{(meas_res.stderr or meas_res.stdout).strip()[-400:]}")

    layout = json.loads((video_dir / "layout.json").read_text(encoding="utf-8"))
    (video_dir / "stage_meta.json").write_text(
        json.dumps({"outline_source": outline_source, "timing_source": timing.get("timing_source")}, ensure_ascii=False),
        encoding="utf-8",
    )
    return layout, timing, outline_source


def _parse_qa_timecodes(issues: list[dict] | None, segments: list[dict] | None = None) -> list[float]:
    times: list[float] = []
    for it in (issues or []):
        if not isinstance(it, dict):
            continue
        tc = str(it.get("timecode") or "").strip()
        m = re.search(r"(\d{1,2}):(\d{2})(?:\.(\d+))?", tc)
        if m:
            sec = int(m.group(1)) * 60 + int(m.group(2))
            if m.group(3):
                sec += float(f"0.{m.group(3)}")
            times.append(float(sec))
    for seg in (segments or []):
        if isinstance(seg, dict):
            try:
                f_val = float(seg.get("from") or 0.0)
                t_val = float(seg.get("to") or f_val)
                times.append((f_val + t_val) * 0.5)
            except (TypeError, ValueError):
                pass
    return times


def prune_markmap_storyboard_clutter(
    storyboard: dict,
    layout: dict,
    timing: dict,
    *,
    issues: list[dict] | None = None,
    segments: list[dict] | None = None,
    strip_all_outer: bool = False,
) -> dict:
    """Deterministically reduce outer-annotation density around VLM-flagged timecodes.

    Converts colliding/dense outer annotations (`sticky`, `brace`, `label`, `arrow`, `mark`, `num`)
    into zero-collision card-internal `highlight`/`underline` strokes while preserving shots and pacing.
    """
    nodes = layout.get("nodes") or []
    sb = json.loads(json.dumps(storyboard, ensure_ascii=False))
    raw_strokes = sb.get("strokes") if isinstance(sb.get("strokes"), list) else []
    issue_times = _parse_qa_timecodes(issues, segments)
    outer_kinds = {"sticky", "brace", "label", "arrow", "mark", "num"}

    kept_outer = 0
    max_outer_allowed = 0 if strip_all_outer else 3
    pruned: list[dict] = []
    for st in raw_strokes:
        if not isinstance(st, dict):
            continue
        kind = str(st.get("kind") or "").strip()
        if kind not in outer_kinds:
            pruned.append(st)
            continue
        t_val = _anchor_seconds(st.get("at") if isinstance(st.get("at"), dict) else {"t": 0.0}, timing)
        near_issue = any(abs(t_val - it_t) <= 6.5 for it_t in issue_times)
        if strip_all_outer or near_issue or kept_outer >= max_outer_allowed or kind == "arrow":
            if kind == "arrow":
                # Convert cross-card arrows to clean underline on destination node if valid
                to_id = st.get("to")
                if isinstance(to_id, int) and 0 <= to_id < len(nodes):
                    fake = {"kind": "underline", "targets": [to_id], "at": st.get("at") or {"t": t_val}}
                    pruned.append(_downgrade_to_internal_stroke(fake, nodes, prefer="underline"))
                continue
            pruned.append(_downgrade_to_internal_stroke(st, nodes, prefer="highlight" if kind in ("sticky", "brace") else "underline"))
        else:
            kept_outer += 1
            pruned.append(st)

    sb["strokes"] = pruned
    return sb


def valid_preview_report(qa):
    if not (
        isinstance(qa, dict)
        and qa.get("pre_render_qa_done") is True
        and type(qa.get("timeline_warnings")) is int
        and qa["timeline_warnings"] == 0
        and isinstance(qa.get("preview_frames"), list)
        and bool(qa["preview_frames"])
    ):
        return False
    vlm_used = qa.get("vlm_qa_used")
    if vlm_used is False:
        return True
    if vlm_used is True:
        vlm_passed = qa.get("vlm_qa_passed")
        if vlm_passed is True:
            return True
        if vlm_passed is False and qa.get("qa_best_effort") is True and qa.get("auto_repaired") is True:
            return True
    return False


def render_markmap(manifest_path: Path, *, progress_cb=None) -> dict:
    """Render a complete 1920x1080@30fps Markmap Explainer MP4 inside `manifest_path.parent`."""
    settings = runtime_settings()
    if not settings:
        raise RuntimeError("思维导图视频运行环境未就绪，请等待系统自动补齐或检查 Markmap 运行环境")
    rt_root, node_cli, browser_path, markmap_bin = settings

    work = manifest_path.parent.resolve()
    spec = json.loads(manifest_path.read_text(encoding="utf-8"))
    narration_wav = work / "narration.wav"
    if not narration_wav.is_file():
        raise RuntimeError("缺少配音文件 narration.wav")

    captions_path = work / "captions.json"
    captions = json.loads(captions_path.read_text(encoding="utf-8")) if captions_path.is_file() else []

    proj = work / "markmap-project"
    tools_dir = proj / "tools"
    video_dir = proj / "video"
    dist_dir = proj / "dist"
    audio_dir = proj / "assets" / "audio"

    def _emit(pct: int) -> None:
        print(f"PROGRESS {pct}", flush=True)
        if progress_cb:
            progress_cb(pct)

    ffmpeg_path = find_tool("ffmpeg")
    ffprobe_path = find_tool("ffprobe")
    if not ffmpeg_path or not ffprobe_path:
        raise RuntimeError("缺少 FFmpeg 或 FFprobe 运行环境")

    env = {
        **safe_environment(),
        "MARKMAP_BROWSER_PATH": str(browser_path),
        "MARKMAP_FFMPEG_PATH": str(ffmpeg_path),
        "MARKMAP_FFPROBE_PATH": str(ffprobe_path),
    }

    # Reuse already-prepared stage (from pixel_media.py AI storyboard step) if intact; otherwise build fresh
    reused_stage = (
        (video_dir / "layout.json").is_file()
        and (video_dir / "timing.json").is_file()
        and (dist_dir / "mindmap.html").is_file()
        and (audio_dir / "demo_tts.wav").is_file()
    )
    if reused_stage:
        _emit(22)
        layout = json.loads((video_dir / "layout.json").read_text(encoding="utf-8"))
        timing = json.loads((video_dir / "timing.json").read_text(encoding="utf-8"))
        stage_meta = {}
        if (video_dir / "stage_meta.json").is_file():
            try:
                stage_meta = json.loads((video_dir / "stage_meta.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                stage_meta = {}
        outline_source = str(stage_meta.get("outline_source") or "unknown")
    else:
        _emit(10)
        layout, timing, outline_source = prepare_markmap_stage(
            work,
            title=spec.get("title") or "",
            body=spec.get("body") or "",
            captions=captions,
            allow_rule_fallback=not spec.get("strict_ai_director"),
        )
        _emit(22)

    _emit(28)
    # 6. Author storyboard.json (AI storyboard plan validated & 2D-collision-solved against real layout/timing)
    markmap_style = str(spec.get("markmap_style") or "clean").strip().lower()
    if markmap_style not in ("clean", "rich"):
        markmap_style = "clean"
    badge_enabled = spec.get("markmap_badge_enabled")
    if badge_enabled is not None:
        badge_enabled = bool(badge_enabled)
    allow_rule_fallback = not bool(spec.get("strict_ai_director"))

    ai_plan = None
    storyboard_source = outline_source
    ai_plan_path = work / "markmap_storyboard_plan.json"
    if ai_plan_path.is_file():
        try:
            parsed_plan = json.loads(ai_plan_path.read_text(encoding="utf-8"))
            if isinstance(parsed_plan, dict) and isinstance(parsed_plan.get("shots"), list) and parsed_plan["shots"]:
                ai_plan = parsed_plan
                storyboard_source = "ai_markmap_storyboard"
        except (OSError, ValueError):
            ai_plan = None

    pre_qa_report: dict = {}
    pre_qa_path = work / "markmap_qa_report.json"
    if pre_qa_path.is_file():
        try:
            parsed_qa = json.loads(pre_qa_path.read_text(encoding="utf-8"))
            if isinstance(parsed_qa, dict):
                pre_qa_report = parsed_qa
        except (OSError, ValueError):
            pre_qa_report = {}

    if not allow_rule_fallback:
        if not ai_plan or outline_source != "ai_markmap_outline":
            raise RuntimeError("思维导图缺少有效 AI 分镜或大纲")
        if not valid_preview_report(pre_qa_report):
            raise RuntimeError("思维导图预览或视觉审片未通过")

    # Reuse already QA-verified timeline + player from pixel_media pre-render VLM QA stage if intact!
    reused_player = (
        reused_stage
        and bool(pre_qa_report.get("pre_render_qa_done"))
        and (video_dir / "timeline.json").is_file()
        and (video_dir / "player.html").is_file()
        and (video_dir / "storyboard.json").is_file()
    )
    if not allow_rule_fallback and not reused_player:
        raise RuntimeError("导图审片后的工程文件缺失，请重新编排")
    if reused_player:
        storyboard = json.loads((video_dir / "storyboard.json").read_text(encoding="utf-8"))
        timeline = json.loads((video_dir / "timeline.json").read_text(encoding="utf-8"))
        timeline_warnings = int(pre_qa_report.get("timeline_warnings") or 0)
        preview_frames = list(pre_qa_report.get("preview_frames") or [])
    else:
        storyboard, timeline, preview_frames = build_markmap_player_and_preview(
            work,
            layout,
            timing,
            ai_plan=ai_plan,
            owner_persona=spec.get("owner_persona"),
            prompt=spec.get("prompt") or "",
            markmap_style=markmap_style,
            badge_enabled=badge_enabled,
            allow_rule_fallback=allow_rule_fallback,
            max_preview_frames=6,
        )
        timeline_warnings = 0

    video_duration = float(timeline["meta"]["videoDuration"])
    total_frames = max(1, int(round(video_duration * FPS)))

    mix_res = subprocess.run([sys.executable, "make_mix.py"], cwd=tools_dir, env=env, capture_output=True, text=True, timeout=120)
    if mix_res.returncode != 0 or not (audio_dir / "mix.wav").is_file():
        raise RuntimeError(f"Markmap 混音失败：{(mix_res.stderr or mix_res.stdout).strip()[-400:]}")

    _emit(35)
    # 8. Render 1920x1080@30fps MP4 directly via Playwright -> ffmpeg stdin pipe
    # Use 2 parallel streaming chunks for longer videos (> 1200 frames / 40s) to double throughput while keeping RAM bounded.
    output_mp4 = work / "video.mp4"
    preset = "fast" if total_frames > 900 else "medium"
    if total_frames <= 1200:
        proc = subprocess.Popen(
            [
                *node_cli, "render_pipe.mjs",
                "--from", "0", "--to", str(total_frames),
                "--out", str(output_mp4),
                "--audio", str(audio_dir / "mix.wav"),
                "--ffmpeg", str(ffmpeg_path),
                "--preset", preset, "--crf", "18",
                "--progress-base", "35", "--progress-span", "58",
            ],
            cwd=tools_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        tail_lines: list[str] = []
        assert proc.stdout is not None
        for line in proc.stdout:
            s = line.strip()
            if s.startswith("PROGRESS "):
                print(s, flush=True)
            elif s:
                tail_lines.append(s)
                if len(tail_lines) > 20:
                    tail_lines.pop(0)
        rc = proc.wait(timeout=1800)
        if rc != 0 or not output_mp4.is_file():
            raise RuntimeError(f"Markmap 视频渲染失败（rc={rc}）：{' | '.join(tail_lines[-6:])}")
    else:
        n_workers = 2
        chunk_size = math.ceil(total_frames / n_workers)
        chunks_dir = video_dir / "chunks"
        chunks_dir.mkdir(parents=True, exist_ok=True)
        chunk_jobs = []
        for ci in range(n_workers):
            a = ci * chunk_size
            b = min(total_frames, a + chunk_size)
            if a < b:
                chunk_jobs.append((ci, a, b, chunks_dir / f"c_{ci:02d}.mp4"))

        def _render_chunk(job_tuple):
            ci, a, b, chunk_mp4 = job_tuple
            res = subprocess.run(
                [
                    *node_cli, "render_pipe.mjs",
                    "--from", str(a), "--to", str(b),
                    "--out", str(chunk_mp4),
                    "--ffmpeg", str(ffmpeg_path),
                    "--preset", preset, "--crf", "18",
                ],
                cwd=tools_dir,
                env=env,
                capture_output=True,
                text=True,
                timeout=1800,
            )
            if res.returncode != 0 or not chunk_mp4.is_file():
                raise RuntimeError(f"分块 {ci} 渲染失败：{(res.stderr or res.stdout).strip()[-400:]}")
            return ci, chunk_mp4

        done_chunks = 0
        with ThreadPoolExecutor(max_workers=len(chunk_jobs)) as pool:
            futs = [pool.submit(_render_chunk, cj) for cj in chunk_jobs]
            for fut in as_completed(futs):
                fut.result()
                done_chunks += 1
                _emit(35 + int(done_chunks * 50 / len(chunk_jobs)))

        concat_list = chunks_dir / "concat.txt"
        concat_list.write_text(
            "\n".join(f"file '{cj[3].as_posix()}'" for cj in chunk_jobs) + "\n",
            encoding="utf-8",
        )
        mux_res = subprocess.run(
            [
                str(ffmpeg_path), "-y", "-loglevel", "error",
                "-f", "concat", "-safe", "0", "-i", str(concat_list),
                "-i", str(audio_dir / "mix.wav"),
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-af", "apad", "-shortest", "-movflags", "+faststart",
                str(output_mp4),
            ],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if mux_res.returncode != 0 or not output_mp4.is_file():
            raise RuntimeError(f"Markmap 分块合成失败：{mux_res.stderr.strip()[-400:]}")

    _emit(94)
    # 9. Export official deliverables BEFORE cleaning temporary project folder:
    #    - mindmap.html (offline interactive mindmap)
    #    - mindmap-overview.png (high-res 2x Retina 导图全览.png via shot_overview.mjs)
    #    - markmap_outline.md + narration.srt
    has_mindmap_html = False
    if (dist_dir / "mindmap.html").is_file():
        try:
            shutil.copy2(dist_dir / "mindmap.html", work / "mindmap.html")
            has_mindmap_html = True
        except OSError:
            pass
    if (proj / "outline.md").is_file():
        try:
            shutil.copy2(proj / "outline.md", work / "markmap_outline.md")
        except OSError:
            pass
    if not (work / "narration.srt").is_file():
        try:
            write_srt_from_timing(timing, work / "narration.srt")
        except OSError:
            pass

    has_overview_png = False
    try:
        ov_res = subprocess.run([*node_cli, "shot_overview.mjs"], cwd=tools_dir, env=env, capture_output=True, text=True, timeout=60)
        ov_src = dist_dir / "导图全览.png"
        if ov_res.returncode == 0 and ov_src.is_file():
            shutil.copy2(ov_src, work / "mindmap-overview.png")
            has_overview_png = True
    except Exception:
        has_overview_png = False

    qa_summary = {
        "timeline_warnings": timeline_warnings,
        "preview_frame_count": len(preview_frames),
        "timing_source": timing.get("timing_source") or "measured_narration_segments",
        "alignment_match_ratio": timing.get("alignment_match_ratio"),
        "alignment_warning": timing.get("alignment_warning") or "",
        "vlm_qa_used": bool(pre_qa_report.get("vlm_qa_used")),
        "vlm_qa_passed": pre_qa_report.get("vlm_qa_passed"),
        "vlm_qa_summary": pre_qa_report.get("vlm_qa_summary") or "",
        "auto_repaired": bool(pre_qa_report.get("auto_repaired")),
    }
    meta = {
        "lanshu_engine": "markmap",
        "markmap_cli": MARKMAP_CLI_VERSION,
        "markmap_style": markmap_style,
        "badge_enabled": bool(storyboard.get("badge")),
        "storyboard_source": storyboard_source,
        "outline_source": outline_source,
        "timing": timing.get("timing_source") or "measured_narration_segments",
        "resolution": "1920x1080",
        "aspect_ratio": "16:9",
        "fps": FPS,
        "nodes": len(layout.get("nodes") or []),
        "shots": len(timeline.get("shots") or []),
        "strokes": len(timeline.get("strokes") or []),
        "duration": round(video_duration, 3),
        "has_mindmap_html": has_mindmap_html,
        "has_overview_png": has_overview_png,
        "has_narration_srt": (work / "narration.srt").is_file(),
        "qa": qa_summary,
    }
    (work / "markmap-render.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.rmtree(proj, ignore_errors=True)
    return meta
