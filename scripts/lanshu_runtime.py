"""Stage and render the versioned Lanshu HyperFrames projects."""

import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import wave

if __package__:
    from .video_schemes import render_options, split_emphasis_terms
else:
    from video_schemes import render_options, split_emphasis_terms


SOURCES = Path(__file__).resolve().parent / "lanshu_upstream"
HF_VERSION = "0.8.81"
UPSTREAM_STYLES = {
    "editorial": "v1-editorial",
    "signal": "v2-signal",
    "notebook": "v3-notebook",
    "paper": "v4-paper",
    "comic": "v5-comic",
    "drafting": "v7-drafting",
    "chalkboard": "v8-chalkboard",
    "reasoning": "v10-reasoning",
    "casefile": "v11-casefile",
    "sitcom": "v12-sitcom",
}
STYLE_FONTS = {
    "editorial": ("instrument", "ibm-plex"),
    "signal": ("smiley", "jetbrains"),
    "notebook": ("xiaowei", "long-cang", "caveat"),
    "paper": ("kuaile", "archivo-black"),
    "comic": ("bangers",),
    "drafting": ("archivo", "jetbrains", "instrument"),
    "chalkboard": ("kuaile", "long-cang", "patrick"),
    "reasoning": ("stix", "jetbrains"),
    "casefile": ("special-elite", "long-cang", "jetbrains"),
    "sitcom": ("jetbrains", "long-cang", "qingke"),
}
FONT_PACKS = {
    "sans": "@fontsource-variable/noto-sans-sc",
    "serif": "@fontsource-variable/noto-serif-sc",
    "archivo": "@fontsource-variable/archivo",
    "archivo-black": "@fontsource/archivo-black",
    "bangers": "@fontsource/bangers",
    "caveat": "@fontsource-variable/caveat",
    "geist": "@fontsource-variable/geist",
    "geist-mono": "@fontsource-variable/geist-mono",
    "ibm-plex": "@fontsource/ibm-plex-mono",
    "instrument": "@fontsource/instrument-serif",
    "jetbrains": "@fontsource-variable/jetbrains-mono",
    "kuaile": "@fontsource/zcool-kuaile",
    "long-cang": "@fontsource/long-cang",
    "patrick": "@fontsource/patrick-hand",
    "qingke": "@fontsource/zcool-qingke-huangyou",
    "special-elite": "@fontsource/special-elite",
    "stix": "@fontsource-variable/stix-two-text",
    "xiaowei": "@fontsource/zcool-xiaowei",
}
SMILEY_PACK = "@chinese-fonts/dyh/dist/SmileySans-Oblique"
UNIT = re.compile(r"[A-Za-z]+|\d+(?:\.\d+)?|[^\s]")
STAMPED_TAG = re.compile(r'<[a-z][^>]*\bdata-stamp="(story|narration)"[^>]*>')
FONT_DECLARATION = re.compile(r"@font-face\s*\{[^{}]*?assets/fonts/[^{}]*?\}", re.S)
RENDER_PERCENT = re.compile(r"^\s*[█░]+\s+(\d{1,3})%\s")
DEPENDENCY_PATHS = (
    "hyperframes/bin/hyperframes.mjs", "gsap/dist/gsap.min.js",
    f"{SMILEY_PACK}/result.css", *(f"{package}/index.css" for package in FONT_PACKS.values()),
)
OUTRO_GAP_SECONDS = 0.15
OUTRO_TAIL_SECONDS = 2.95


def managed_runtime_base():
    raw = os.environ.get("ACQUISITION_VIDEO_RUNTIME_DIR", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    data_dir = os.environ.get("ACQUISITION_DATA_DIR", "").strip()
    if data_dir:
        return (Path(data_dir).expanduser().resolve() / "video-runtime")
    return None


def managed_bin_dirs():
    base = managed_runtime_base()
    if not base:
        return []
    dirs = [base / "node" / "bin", base / "bin"]
    return [str(d) for d in dirs if d.is_dir()]


def augmented_path(base_path=None):
    current = os.environ.get("PATH", "") if base_path is None else base_path
    managed = managed_bin_dirs()
    if not managed:
        return current
    parts = [p for p in current.split(os.pathsep) if p]
    merged = []
    for entry in [*managed, *parts]:
        if entry not in merged:
            merged.append(entry)
    return os.pathsep.join(merged)


def find_tool(name):
    return shutil.which(name, path=augmented_path())


def runtime_root():
    path = os.environ.get("ACQUISITION_LANSHU_RUNTIME")
    if path:
        return Path(path).expanduser().resolve()
    base = managed_runtime_base()
    if base and (base / "lanshu" / "runtime.json").is_file():
        return (base / "lanshu").resolve()
    return Path.home() / ".local/share/acquisition-space/lanshu"


def safe_environment():
    env = {
        key: os.environ[key]
        for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME",
                    "ACQUISITION_VIDEO_RUNTIME_DIR", "ACQUISITION_DATA_DIR")
        if key in os.environ
    }
    path_val = augmented_path(env.get("PATH", ""))
    if path_val:
        env["PATH"] = path_val
    ffmpeg_path = find_tool("ffmpeg")
    ffprobe_path = find_tool("ffprobe")
    if ffmpeg_path:
        env["HYPERFRAMES_FFMPEG_PATH"] = ffmpeg_path
    if ffprobe_path:
        env["HYPERFRAMES_FFPROBE_PATH"] = ffprobe_path
    return {**env, "HYPERFRAMES_NO_TELEMETRY": "1", "DO_NOT_TRACK": "1"}


def executable(path):
    return path.is_absolute() and path.is_file() and os.access(path, os.X_OK)


def node_command(node, mac_arch):
    return ["/usr/bin/arch", f"-{mac_arch}", str(node)] if mac_arch else [str(node)]


def runtime_settings():
    root = runtime_root()
    try:
        metadata = json.loads((root / "runtime.json").read_text())
        node, browser = Path(metadata["node"]), Path(metadata["browser"])
        lock = (root / "package-lock.json").read_bytes()
    except (OSError, KeyError, TypeError, ValueError):
        return None
    mac_arch = metadata.get("mac_arch")
    valid_arches = ("arm64", "x86_64") if os.uname().sysname == "Darwin" else (None,)
    if (metadata.get("hyperframes") != HF_VERSION or lock != (SOURCES / "package-lock.json").read_bytes()
            or mac_arch not in valid_arches
            or not executable(node) or not executable(browser)
            or not all((root / "node_modules" / name).is_file() for name in DEPENDENCY_PATHS)
            or not all(find_tool(name) for name in ("ffmpeg", "ffprobe"))
            or not (SOURCES / "performed_beats.js").is_file()):
        return None
    return root, node_command(node, mac_arch), browser


def runtime_ready():
    return runtime_settings() is not None


def style_background(style):
    kit = UPSTREAM_STYLES.get(style, UPSTREAM_STYLES["editorial"])
    css = (SOURCES / "kits" / kit / "kit.css").read_text(encoding="utf-8")
    return re.search(r"--kit-bg:\s*(#[0-9a-fA-F]{6});", css)[1]


def install_runtime(browser=None):
    root = runtime_root()
    settings = runtime_settings()
    if settings and (browser is None or Path(browser).expanduser().resolve() == settings[2]):
        return root
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm or not all(shutil.which(name) for name in ("ffmpeg", "ffprobe")):
        raise RuntimeError("蓝书运行环境需要 Node.js 22.12 以上、npm、FFmpeg 和 ffprobe")
    env = safe_environment()
    architectures = ("arm64", "x86_64") if os.uname().sysname == "Darwin" else (None,)
    probe = ("const [major,minor]=process.versions.node.split('.').map(Number);"
             "if(major<22 || major===22 && minor<12) process.exit(1);"
             "console.log(process.platform,process.arch)")
    for mac_arch in architectures:
        node_cli = node_command(node, mac_arch)
        result = subprocess.run([*node_cli, "-e", probe], capture_output=True, text=True,
                                env=env, timeout=15)
        if result.returncode == 0:
            platform, cpu = result.stdout.strip().split()
            break
    else:
        raise RuntimeError("蓝书运行环境需要可执行的 Node.js 22.12 以上版本")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    (root / "runtime.json").unlink(missing_ok=True)
    for file in ("package.json", "package-lock.json"):
        shutil.copyfile(SOURCES / file, root / file)
    subprocess.run([*node_cli, npm, "ci", "--include=optional", f"--cpu={cpu}", f"--os={platform}",
                    "--ignore-scripts", "--no-audit", "--no-fund", "--omit=dev",
                    "--registry", "https://registry.npmjs.org"], cwd=root, env=env, check=True, timeout=300)
    cli = [*node_cli, str(root / "node_modules/hyperframes/bin/hyperframes.mjs")]
    subprocess.run([*cli, "--version"], cwd=root, env=env, check=True, timeout=30)
    if browser is None:
        subprocess.run([*cli, "browser", "ensure"], cwd=root, env=env, check=True, timeout=300)
        result = subprocess.run([*cli, "browser", "path"], cwd=root, env=env, check=True,
                                capture_output=True, text=True, timeout=20)
        browser = Path(result.stdout.strip())
    else:
        browser = Path(browser).expanduser().resolve()
    if not executable(browser):
        raise RuntimeError("蓝书渲染浏览器不可执行")
    subprocess.run([str(browser), "--version"], check=True, env=env, timeout=10)
    pending = root / ".runtime.json.tmp"
    pending.write_text(json.dumps({"hyperframes": HF_VERSION, "node": node, "browser": str(browser),
                                   "mac_arch": mac_arch}))
    pending.replace(root / "runtime.json")
    return root


def local_html(source, duration, narration_duration, style, font_css, large_captions=False):
    """Fill trusted composition slots and remove every downloaded-at-render dependency."""
    source = source.replace("https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js",
                            "assets/vendor/gsap.min.js")
    source = source.replace("https://cdn.jsdelivr.net/npm/three@0.181.2/", "./assets/vendor/three/")
    source = FONT_DECLARATION.sub("", source)
    link = (
        f'<style>\n{font_css}\n</style>\n'
        f'<meta name="upstream-style" content="{UPSTREAM_STYLES[style]}">\n'
        '<link rel="stylesheet" href="assets/acquisition.css">\n'
    )
    if large_captions:
        link += '<style>.kit-cap { scale: 1.14; font-weight: 700; }</style>\n'
    source = source.replace("</head>", link + "</head>", 1)
    lengths = {"story": duration, "narration": narration_duration}

    def stamp(match):
        markup = match[0]
        duration_attr = f'data-duration="{lengths[match[1]]:.5f}"'
        if 'data-duration="' not in markup:
            return markup[:-1] + " " + duration_attr + ">"
        return re.sub(r'data-duration="[^"]+"', duration_attr, markup, count=1)

    return STAMPED_TAG.sub(stamp, source)


def words_at(text, start, end):
    units = UNIT.findall(text)
    weights = [
        0.28 if not unit[0].isalnum() else min(4, max(1, len(unit) * 0.65))
        for unit in units
    ]
    total = sum(weights)
    words = []
    elapsed = 0.0
    for unit, weight in zip(units, weights):
        words.append([unit, round(start + (end - start) * elapsed / total, 4)])
        elapsed += weight
    return words


def best_beat(beats, start, end):
    if not beats:
        return {}
    def overlap(beat):
        return max(0, min(end, beat["end"]) - max(start, beat["start"]))

    match = max(beats, key=overlap)
    return match if overlap(match) else {}


def _align_line_words(text, start, end, whisper_words):
    """Map Whisper word timestamps onto text units inside [start, end], fallback to words_at."""
    if not whisper_words:
        return words_at(text, start, end)
    in_win = [w for w in whisper_words if start - 0.18 <= float(w[0]) < end + 0.12]
    if len(in_win) < 2:
        return words_at(text, start, end)
    units = UNIT.findall(text)
    if not units:
        return words_at(text, start, end)
    # Build character-level timestamp table from in-window Whisper words
    char_times = []
    for w_start, w_end, w_text in in_win:
        clean = re.sub(r"\s+", "", str(w_text or ""))
        if not clean:
            continue
        ws = max(start, min(end - 0.01, float(w_start)))
        we = max(ws, min(end, float(w_end)))
        for idx, _ in enumerate(clean):
            char_times.append(ws + (we - ws) * (idx / max(1, len(clean))))
    if len(char_times) < max(2, len(units) // 3):
        return words_at(text, start, end)
    mapped = []
    n_chars = len(char_times)
    n_units = len(units)
    for idx, unit in enumerate(units):
        pos = min(n_chars - 1, int(idx * n_chars / max(1, n_units)))
        t = max(start, min(end - 0.005, char_times[pos]))
        if mapped and t < mapped[-1][1]:
            t = mapped[-1][1]
        mapped.append([unit, round(t, 4)])
    return mapped


def offline_lanshu_words(work, narration, duration):
    """Run local faster-whisper word alignment for Lanshu when cached locally."""
    import importlib.util
    from tempfile import TemporaryDirectory

    if importlib.util.find_spec("faster_whisper") is None:
        return None
    transcribe = Path(__file__).resolve().parent / "transcribe.py"
    if not transcribe.is_file():
        return None
    cache_dirs = []
    if os.environ.get("HF_HOME"):
        cache_dirs.append(Path(os.environ["HF_HOME"]).expanduser() / "hub")
    base = managed_runtime_base()
    if base:
        cache_dirs.append(base / "hf-cache" / "hub")
    cache_dirs.append(Path.home() / ".cache/huggingface/hub")
    model = next(
        (p for cache in cache_dirs
         if cache.is_dir()
         for size in ("small", "base", "medium")
         for p in sorted(cache.glob(f"models--Systran--faster-whisper-{size}/snapshots/*"))
         if (p / "model.bin").is_file() and (p / "config.json").is_file()),
        None,
    )
    if model is None:
        return None
    try:
        with TemporaryDirectory(prefix="lanshu-word-timing-", dir=work) as temp:
            subprocess.run(
                [sys.executable, str(transcribe), str(narration), temp, "--model", str(model)],
                env={**os.environ, "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"},
                check=True, capture_output=True, timeout=max(180, min(360, duration * 3)),
            )
            return json.loads((Path(temp) / "words.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def make_story(title, captions, storyboard, duration, emphasis="", aligned_words=None, persona=None):
    if not isinstance(captions, list) or not captions or not 0.25 <= duration <= 600:
        raise ValueError("蓝书配音或字幕格式无效")
    focus = tuple(split_emphasis_terms(emphasis))
    lines, previous_end = [], 0
    for i, caption in enumerate(captions, 1):
        start, end, text = caption
        if not (math.isfinite(start) and math.isfinite(end) and previous_end <= start < end <= duration + 0.005
                and isinstance(text, str) and text.strip()):
            raise ValueError("蓝书字幕时序无效")
        end = min(end, duration)
        visual = best_beat(storyboard.get("beats", []), start, end)
        words = _align_line_words(text, start, end, aligned_words)
        line_emph = [term for term in focus if term in text]
        if not focus and isinstance(visual, dict):
            for kw in (visual.get("keywords") or []):
                if kw and kw in text and kw not in line_emph:
                    line_emph.append(kw)
        lines.append({"i": i, "text": text, "start": start, "end": end, "words": words, "visual": visual,
                      "emphasis": line_emph[:3]})
        previous_end = end
    closing = lines[-1] if len(lines) > 2 else None
    main_lines = lines[:-1] if closing else lines

    def _line_beat_sig(line_item):
        v = line_item.get("visual") if isinstance(line_item.get("visual"), dict) else {}
        layout = str(v.get("layout") or v.get("kind") or "").strip()
        hl = str(v.get("headline") or v.get("label") or "").strip()
        if isinstance(v.get("start"), (int, float)) and isinstance(v.get("end"), (int, float)) and (layout or hl):
            return f"{float(v['start']):.2f}-{float(v['end']):.2f}|{layout}|{hl}"
        if layout or hl:
            return f"{layout}|{hl}|{str(v.get('subline') or v.get('summary') or '').strip()}"
        return f"line-{line_item['i']}"

    # Group consecutive lines belonging to the same visual beat into atomic runs so chapter boundaries
    # NEVER split a single storyboard beat across two adjacent chapters.
    beat_runs = []
    for line_item in main_lines:
        sig = _line_beat_sig(line_item)
        if beat_runs and beat_runs[-1][0] == sig:
            beat_runs[-1][1].append(line_item)
        else:
            beat_runs.append((sig, [line_item]))

    story_chapters = storyboard.get("chapters") if isinstance(storyboard, dict) else None
    desired_chapters = (
        min(5, len(story_chapters))
        if isinstance(story_chapters, list) and len(story_chapters) >= 2
        else min(5, max(1, math.ceil(len(main_lines) / max(3, math.ceil(len(main_lines) / 5)))))
    )
    num_chapters = max(1, min(desired_chapters, len(beat_runs)))

    def _partition_runs(runs, k):
        m = len(runs)
        if k <= 1 or m <= 1:
            return [[ln for _, grp in runs for ln in grp]]
        if k >= m:
            return [list(grp) for _, grp in runs]
        weights = [len(grp) for _, grp in runs]
        pref = [0]
        for w in weights:
            pref.append(pref[-1] + w)
        target = pref[-1] / k
        dp = [[float("inf")] * (m + 1) for _ in range(k + 1)]
        parent = [[-1] * (m + 1) for _ in range(k + 1)]
        dp[0][0] = 0.0
        for parts in range(1, k + 1):
            for end_idx in range(parts, m - (k - parts) + 1):
                for split_idx in range(parts - 1, end_idx):
                    cost = dp[parts - 1][split_idx] + (pref[end_idx] - pref[split_idx] - target) ** 2
                    if cost < dp[parts][end_idx]:
                        dp[parts][end_idx] = cost
                        parent[parts][end_idx] = split_idx
        bounds = []
        cur = m
        for parts in range(k, 0, -1):
            prev = parent[parts][cur]
            bounds.append((prev, cur))
            cur = prev
        bounds.reverse()
        return [[ln for _, grp in runs[a:b] for ln in grp] for a, b in bounds]

    chapter_groups = _partition_runs(beat_runs, num_chapters)
    chapters, points, notes = [], [], {}
    for ch_idx, group in enumerate(chapter_groups):
        n = ch_idx + 1
        start = group[0]["start"] if ch_idx else 0
        tail = (
            chapter_groups[ch_idx + 1][0]["start"]
            if ch_idx + 1 < len(chapter_groups)
            else (closing["start"] if closing else duration)
        )
        custom_title = (
            story_chapters[n - 1].get("title")
            if isinstance(story_chapters, list) and n - 1 < len(story_chapters) and isinstance(story_chapters[n - 1], dict)
            else None
        )
        tag = custom_title or group[0]["visual"].get("headline") or group[0]["visual"].get("label") or group[0]["text"][:12].rstrip("，。；！？")
        key = f"part-{n}"
        chapters.append({"n": n, "key": key, "title": str(tag)[:16], "start": start, "end": tail})
        points.append({"n": n, "title": str(tag)[:12], "text": group[0]["text"][:32]})
        chapter_notes = []
        for line in group:
            line["chapter"] = key
            chapter_notes.append(line["visual"].get("headline") or line["visual"].get("label") or line["text"][:18])
        notes[key] = chapter_notes

    custom_recap = storyboard.get("recap_points") if isinstance(storyboard, dict) else None
    if isinstance(custom_recap, list) and custom_recap and not focus:
        recap_pts = [
            {"n": idx + 1, "title": str(pt.get("title") or "")[:12], "text": str(pt.get("text") or "")[:32]}
            for idx, pt in enumerate(custom_recap[:4])
            if isinstance(pt, dict) and (pt.get("title") or pt.get("text"))
        ]
        if recap_pts and all(pt["text"] for pt in recap_pts):
            # Only replace recap points when story came from AI director
            if str(storyboard.get("source", "")).startswith("ai_"):
                points = recap_pts

    total = round(duration + OUTRO_TAIL_SECONDS, 5)
    persona_dict = persona if isinstance(persona, dict) and (persona.get("name") or persona.get("role")) else None
    persona_name = str(persona_dict.get("name") or "").strip() if persona_dict else ""
    persona_role = str(persona_dict.get("role") or "").strip() if persona_dict else ""
    persona_display = str(persona_dict.get("display") or "").strip() if persona_dict else ""
    outro_tagline = (
        f"我是{persona_name}，{persona_role}，欢迎前来咨询。" if (persona_name and persona_role)
        else f"我是{persona_name}，欢迎前来咨询。" if persona_name
        else f"我是{persona_role}，欢迎前来咨询。" if persona_role
        else lines[-1]["text"][:28]
    )
    story = {
        "title": title, "subtitle": persona_display, "duration": total, "lines": lines, "chapters": chapters,
        "facts": {}, "notes": notes,
        "recap": {"start": round(duration + OUTRO_GAP_SECONDS, 5), "end": total, "center": title[:22],
                  "tagline": outro_tagline[:34], "points": points,
                  **({"presenter": persona_display} if persona_display else {})},
    }
    if persona_dict:
        story["persona"] = persona_dict
    if closing:
        cue = closing["visual"].get("cue")
        story["end"] = {"line": closing["i"], "start": closing["start"],
                        "emphasis": closing["emphasis"] or ([cue] if cue and cue in closing["text"] else [])}
    return story


def stage_web_dependencies(project, modules, style):
    assets = project / "assets"
    (assets / "vendor").mkdir(parents=True)
    shutil.copyfile(modules / "gsap/dist/gsap.min.js", assets / "vendor/gsap.min.js")
    font_styles = []
    for name in ("sans", "serif", *STYLE_FONTS[style]):
        dest = assets / "fonts" / name
        if name == "smiley":
            source = modules / SMILEY_PACK
            shutil.copytree(source, dest, ignore=shutil.ignore_patterns("*.css", "*.map", "*.js", "*.d.ts"))
            css = (source / "result.css").read_text(encoding="utf-8").replace("Smiley Sans Oblique", "Smiley Sans")
            css = css.replace('local("Smiley Sans"),', '')
            shutil.copyfile(modules / "@chinese-fonts/dyh/LICENSE", dest / "LICENSE")
        else:
            source = modules / FONT_PACKS[name]
            shutil.copytree(source / "files", dest / "files")
            shutil.copyfile(source / "LICENSE", dest / "LICENSE")
            css = (source / "index.css").read_text(encoding="utf-8").replace(" Variable'", "'")
            if name == "instrument":
                css += (source / "400-italic.css").read_text(encoding="utf-8")
        # Keep real font faces visible to the HyperFrames compiler and their binaries local to the project.
        font_styles.append(re.sub(r'''url\((["']?)(?:\./)?''', rf"url(\1assets/fonts/{name}/", css))
    return "\n".join(font_styles)


def prepare_project(manifest, root):
    spec = json.loads(manifest.read_text(encoding="utf-8"))
    work = manifest.parent
    style = spec.get("variant") or "editorial"
    if style not in UPSTREAM_STYLES:
        style = "editorial"
    kit = UPSTREAM_STYLES[style]
    options = render_options(spec.get("prompt", ""))
    storyboard = json.loads((work / "storyboard.json").read_text(encoding="utf-8"))
    narration = work / "narration.wav"
    with wave.open(str(narration), "rb") as audio:
        duration = audio.getnframes() / audio.getframerate()
    captions = json.loads((work / "captions.json").read_text(encoding="utf-8"))
    title = str(spec["title"]).strip()[:48]
    persona = spec.get("owner_persona") or (storyboard.get("persona") if isinstance(storyboard, dict) else None)
    aligned_words = offline_lanshu_words(work, narration, duration)
    story = make_story(title, captions, storyboard, duration, options.get("emphasis", ""),
                       aligned_words=aligned_words, persona=persona)
    project = work / "lanshu-project"
    if project.exists():
        shutil.rmtree(project)
    font_css = stage_web_dependencies(project, root / "node_modules", style)
    lib = project / "lib"
    shutil.copytree(SOURCES / "kits" / kit, lib / "kit", ignore=shutil.ignore_patterns("index.html"))
    shutil.copyfile(SOURCES / "core.js", lib / "core.js")
    with (lib / "story.js").open("w", encoding="utf-8") as stream:
        for var_name, value in (("STORY", story), ("ACQUISITION_BEATS", storyboard.get("beats", [])),
                                ("ACQUISITION_OPTIONS", options), ("ACQUISITION_STYLE", kit),
                                ("ACQUISITION_PERSONA", persona)):
            stream.write(f"window.{var_name} = {json.dumps(value, allow_nan=False)};\n")
    custom_beats = work / "custom_beats.js"
    if custom_beats.is_file():
        shutil.copyfile(custom_beats, project / "beats.js")
        beats_source = "ai_custom_beats"
    else:
        shutil.copyfile(SOURCES / "performed_beats.js", project / "beats.js")
        beats_source = "performed_beats"
    extra_css = (
        '\n.kit-ghost > span { color: rgba(237, 235, 230, 0.56) !important; }'
        if style == "drafting" else ''
    )
    tone_opt = options.get("tone")
    tone_css = ""
    if tone_opt == "warm":
        tone_css = (
            '\n:root { --kit-accent: #c94c24; --acquisition-tone: #c94c24; }'
            '\n#root::after { content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 45;'
            ' background: radial-gradient(circle at 50% 45%, rgba(255,176,92,0.06), rgba(196,78,34,0.12)); }'
        )
    elif tone_opt == "cool":
        tone_css = (
            '\n:root { --kit-accent: #1d86b8; --acquisition-tone: #1d86b8; }'
            '\n#root::after { content: ""; position: fixed; inset: 0; pointer-events: none; z-index: 45;'
            ' background: radial-gradient(circle at 50% 45%, rgba(72,188,242,0.06), rgba(20,96,148,0.13)); }'
        )
    (project / "assets/acquisition.css").write_text(
        ':root { --acquisition-tone: ' + {"warm": "#b25932", "cool": "#24769c"}.get(tone_opt, "currentColor") + '; }'
        '\n.acq-beat-art { pointer-events: none; position: absolute; -webkit-font-smoothing: antialiased;'
        ' -moz-osx-font-smoothing: grayscale; text-rendering: geometricPrecision; font-synthesis: none; }'
        '\n.acq-step-title { font-family: "Noto Sans SC", sans-serif !important; font-weight: 600;'
        ' letter-spacing: 0.02em; line-height: 1.3; font-synthesis: none; }'
        '\n.acq-step-text { font-family: "Noto Sans SC", sans-serif !important; font-weight: 500;'
        ' letter-spacing: 0.02em; line-height: 1.4; font-synthesis: none; }'
        '\n.acq-persona-badge { font-family: "Noto Sans SC", sans-serif; font-synthesis: none;'
        ' -webkit-font-smoothing: antialiased; text-rendering: geometricPrecision; pointer-events: none; }'
        '\n.acq-has-gold-namecard .kit-chap, .acq-has-gold-namecard .kit-recap-badge { left: auto !important; right: 44px !important; }'
        '\n.kit-cap > .acq-emphasis { font-weight: 700; text-decoration: underline; '
        'text-underline-offset: .15em; text-decoration-color: var(--kit-accent, #f19953); }'
        + tone_css + extra_css, encoding="utf-8")
    html = (SOURCES / "kits" / kit / "index.html").read_text(encoding="utf-8")
    (project / "index.html").write_text(local_html(html, story["duration"], duration, style, font_css,
                                                   options.get("large_captions", False)), encoding="utf-8")
    audio = project / "assets/audio"
    audio.mkdir()
    shutil.copyfile(narration, audio / "narration.wav")
    sound_bed(audio / "sfx.wav", story, options, style=style)
    meta = {
        "lanshu_engine": "hyperframes",
        "beats_source": beats_source,
        "timing": "offline_word_alignment" if aligned_words else "measured_narration_segments",
        "storyboard_source": storyboard.get("source", "rule_storyboard"),
        "style": style,
    }
    (work / "lanshu-render.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return project


def sound_bed(path, story, options, style="editorial"):
    """Synthesize style-matched foley cues and warm musical bed cleanly below narration."""
    from array import array
    import random

    rate = 22050
    duration = float(story["duration"])
    total_samples = max(1, math.ceil(rate * duration))
    buf = [0.0] * total_samples

    # 1) Warm harmonic background bed tailored to style mood
    if options.get("music", True):
        chords = {
            "signal": ((130.81, 196.0, 246.94), (110.0, 164.81, 220.0), (146.83, 220.0, 261.63), (98.0, 146.83, 196.0)),
            "comic": ((174.61, 220.0, 261.63), (196.0, 246.94, 293.66), (164.81, 196.0, 246.94), (146.83, 196.0, 220.0)),
        }.get(style, ((130.81, 164.81, 196.0), (110.0, 130.81, 164.81), (146.83, 174.61, 220.0), (98.0, 123.47, 146.83)))
        bar_sec = 2.8
        for idx in range(total_samples):
            t = idx / rate
            chord = chords[int(t // bar_sec) % len(chords)]
            phase = t % bar_sec
            env = min(1.0, phase / 0.32, (bar_sec - phase) / 0.45, t / 0.2, (duration - t) / 0.5)
            pad = (
                0.55 * math.sin(math.tau * chord[0] * t)
                + 0.30 * math.sin(math.tau * chord[1] * t)
                + 0.22 * math.sin(math.tau * chord[2] * t)
            )
            # Soft marimba/pluck pulse on bar downbeat
            pluck = math.exp(-7.5 * phase) * 0.45 * math.sin(math.tau * (chord[2] * 2.0) * t)
            buf[idx] += 210.0 * env * (pad + pluck)

    # 2) Style-matched foley SFX helper
    rng = random.Random(42)

    def add_tone(at_sec, freq, dur_sec, amp, *, sweep=1.0, noise=0.0):
        start_i = max(0, min(total_samples - 1, round(rate * at_sec)))
        n = min(round(rate * dur_sec), total_samples - start_i)
        for off in range(n):
            t = off / rate
            env = min(1.0, t / 0.008) * math.exp(-t / max(0.02, dur_sec * 0.32))
            f_now = freq * (1.0 + (sweep - 1.0) * (t / max(0.01, dur_sec)))
            sig = math.sin(math.tau * f_now * t)
            if noise > 0:
                sig = (1.0 - noise) * sig + noise * (rng.random() * 2.0 - 1.0)
            buf[start_i + off] += amp * env * sig

    # Chapter transition chime / page turn
    for ch in (story.get("chapters") or [])[1:]:
        at = float(ch.get("start", 0.0))
        if style in ("notebook", "paper", "drafting"):
            add_tone(at, 920.0, 0.14, 520.0, sweep=0.65, noise=0.65)
        elif style == "casefile":
            add_tone(at, 130.0, 0.14, 1150.0, sweep=0.55, noise=0.25)
        else:
            add_tone(at, 523.25, 0.22, 680.0, sweep=1.12)

    # Per-line visual cue foley
    tone_map = {
        "hero": 392.0, "compare": 466.0, "bars": 523.0, "number": 587.0,
        "formula": 494.0, "steps": 523.0, "receipt": 440.0, "warning": 246.0,
        "chalk": 620.0, "journey": 554.0, "dialogue": 440.0, "summary": 659.0,
    }
    for line in story.get("lines") or []:
        visual = line.get("visual") or {}
        layout = visual.get("layout") or visual.get("kind") or "chalk"
        cue_at = visual.get("cue_at")
        if not isinstance(cue_at, (int, float)) or not math.isfinite(cue_at):
            cue_at = line["start"]
        at = max(line["start"], min(float(cue_at), line["end"]))
        hz = tone_map.get(layout, 440.0)
        if style == "chalkboard":
            # Tactile chalk tap + quick scratch
            add_tone(at, 1180.0, 0.08, 620.0, sweep=0.8, noise=0.55)
            add_tone(at + 0.07, 940.0, 0.07, 460.0, sweep=0.9, noise=0.6)
        elif style == "casefile":
            # Typewriter clack + stamp thump on warning/compare
            add_tone(at, 1450.0, 0.045, 720.0, noise=0.5)
            if layout in ("warning", "compare", "summary"):
                add_tone(at + 0.05, 115.0, 0.14, 1250.0, sweep=0.5, noise=0.2)
        elif style == "notebook":
            add_tone(at, 860.0, 0.11, 520.0, sweep=1.1, noise=0.45)
        elif style == "comic":
            add_tone(at, hz * 1.15, 0.15, 980.0, sweep=1.35 if layout != "warning" else 0.65)
        elif style in ("signal", "reasoning"):
            add_tone(at, hz * 1.25, 0.12, 740.0, sweep=1.08)
        else:
            add_tone(at, hz, 0.16, 780.0, sweep=1.04)

    samples = array("h", (max(-32767, min(32767, round(v))) for v in buf))
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(samples.tobytes())


def _kill_pgroup(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, AttributeError):
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


def _summarize_hf_check_failure(report, stderr_text, returncode):
    parts = []
    if isinstance(report, dict) and report:
        lint = report.get("lint") if isinstance(report.get("lint"), dict) else {}
        if lint.get("ok") is False:
            findings = [f for f in (lint.get("findings") or []) if isinstance(f, dict) and f.get("severity") == "error"]
            if findings:
                msg = "; ".join(f"{f.get('code') or 'lint'}: {str(f.get('message') or '')[:80]}" for f in findings[:2])
                parts.append(f"lint={msg}")
            else:
                parts.append(f"lint_errors={lint.get('errors')}")
        runtime = report.get("runtime") if isinstance(report.get("runtime"), dict) else {}
        if runtime.get("ok") is False:
            findings = [f for f in (runtime.get("findings") or []) if isinstance(f, dict) and f.get("severity") == "error"]
            if findings:
                msg = "; ".join(f"{f.get('code') or 'runtime'}: {str(f.get('message') or '')[:80]}" for f in findings[:2])
                parts.append(f"runtime={msg}")
            else:
                parts.append("runtime_failed")
    if not parts and stderr_text:
        tail = " | ".join(line.strip() for line in stderr_text.splitlines()[-3:] if line.strip())
        if tail:
            parts.append(tail[:160])
    if not parts:
        parts.append(f"exit={returncode}")
    return "; ".join(parts)[:220]


def _dir_size_bytes(path: Path) -> int:
    total = 0
    try:
        if path.is_file() or path.is_symlink():
            return path.stat().st_size if path.is_file() else 0
        for item in path.rglob("*"):
            if item.is_file() and not item.is_symlink():
                try:
                    total += item.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _hyperframes_history_roots() -> list[Path]:
    roots: list[Path] = []
    seen: set[str] = set()
    candidates = [Path.home() / ".cache" / "hyperframes" / "history"]
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    if xdg:
        candidates.append(Path(xdg).expanduser() / "hyperframes" / "history")
    base = managed_runtime_base()
    if base:
        candidates.append(base / "cache" / "hyperframes" / "history")
    for cand in candidates:
        try:
            key = str(cand.resolve())
        except OSError:
            key = str(cand)
        if key not in seen:
            seen.add(key)
            roots.append(cand)
    return roots


def cleanup_hyperframes_history_cache(
    project_dir: Path | str | None = None,
    *,
    max_age_seconds: int = 1800,
    roots: list[Path] | None = None,
) -> dict[str, int]:
    """Reclaim HyperFrames render history snapshots and stale extract caches without touching active jobs.

    Deletes a history snapshot directory if ANY of the following holds:
      1. Its `project.json` points to `project_dir` (just-finished render).
      2. Its `project.json` points to a directory that no longer exists on disk (orphaned temp/job dir).
      3. Its mtime is older than `max_age_seconds` (stale cache).
    Also removes stale `hyperframes-extract-cache-*` directories in the system temp dir.
    """
    import tempfile
    import time

    now_ts = time.time()
    cutoff = now_ts - max(0, int(max_age_seconds))
    target_dir = None
    if project_dir is not None:
        try:
            target_dir = str(Path(project_dir).expanduser().resolve())
        except OSError:
            target_dir = str(project_dir)

    removed = 0
    freed_bytes = 0
    scan_roots = list(roots) if roots is not None else _hyperframes_history_roots()

    for root in scan_roots:
        if not root.is_dir():
            continue
        for entry in list(root.iterdir()):
            if entry.name.startswith("."):
                continue
            should_remove = False
            try:
                if entry.is_dir():
                    rec_file = entry / "project.json"
                    recorded_dir = None
                    if rec_file.is_file():
                        try:
                            rec = json.loads(rec_file.read_text(encoding="utf-8"))
                            if isinstance(rec, dict) and isinstance(rec.get("dir"), str):
                                recorded_dir = rec["dir"].strip()
                        except (OSError, ValueError):
                            recorded_dir = None
                    if recorded_dir:
                        try:
                            resolved_rec = str(Path(recorded_dir).expanduser().resolve())
                        except OSError:
                            resolved_rec = recorded_dir
                        if target_dir and resolved_rec == target_dir:
                            should_remove = True
                        elif not Path(recorded_dir).exists():
                            should_remove = True
                    if not should_remove and entry.stat().st_mtime <= cutoff:
                        should_remove = True
                elif entry.is_file() and entry.stat().st_mtime <= cutoff:
                    should_remove = True
            except OSError:
                continue

            if should_remove:
                sz = _dir_size_bytes(entry)
                try:
                    if entry.is_dir() and not entry.is_symlink():
                        shutil.rmtree(entry, ignore_errors=True)
                    else:
                        entry.unlink(missing_ok=True)
                    if not entry.exists():
                        removed += 1
                        freed_bytes += sz
                except OSError:
                    pass

    # Clean stale HyperFrames temp frame-extraction caches
    if roots is None:
        tmp_dir = Path(tempfile.gettempdir())
        if tmp_dir.is_dir():
            for entry in list(tmp_dir.glob("hyperframes-extract-cache-*")):
                try:
                    if entry.is_dir() and entry.stat().st_mtime <= cutoff:
                        sz = _dir_size_bytes(entry)
                        shutil.rmtree(entry, ignore_errors=True)
                        if not entry.exists():
                            removed += 1
                            freed_bytes += sz
                except OSError:
                    pass

    return {"removed": removed, "freed_bytes": freed_bytes}


def _run_hf_check_detailed(cli, project, env, *, allow_advisory_visual=True, style=None):
    cmd = [*cli, "check", "--json", "--samples", "4", "--timeout", "18000"]
    if allow_advisory_visual:
        # Built-in official kits ignore advisory WCAG contrast heuristics; skipping full-frame
        # contrast ReadPixels cuts check latency dramatically on headless servers.
        cmd.append("--no-contrast")
    proc = subprocess.Popen(
        cmd,
        cwd=project,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout_text, stderr_text = proc.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        _kill_pgroup(proc)
        return False, "check_timeout>120s"
    except Exception:
        _kill_pgroup(proc)
        raise
    finally:
        _kill_pgroup(proc)
    (project / "hyperframes-check.json").write_text(stdout_text or "", encoding="utf-8")
    try:
        report = json.loads(stdout_text or "{}")
    except (ValueError, AttributeError):
        return False, _summarize_hf_check_failure({}, stderr_text, proc.returncode)
    if not isinstance(report, dict) or not report:
        return False, _summarize_hf_check_failure({}, stderr_text, proc.returncode)
    if report.get("ok") is True and proc.returncode == 0:
        return True, ""
    if not allow_advisory_visual:
        return False, _summarize_hf_check_failure(report, stderr_text, proc.returncode)
    # Official built-in kits may trigger heuristic layout-overlap warnings during fade transitions
    # or slight WCAG contrast advisories (e.g. 4.1 vs 4.5 on kraft paper); allow render whenever
    # HTML/CSS lint and headless browser runtime execution both pass with 0 errors.
    lint = report.get("lint") if isinstance(report.get("lint"), dict) else {}
    runtime = report.get("runtime") if isinstance(report.get("runtime"), dict) else {}
    if lint.get("ok") is True and runtime.get("ok") is True:
        return True, ""
    return False, _summarize_hf_check_failure(report, stderr_text, proc.returncode)


def _run_hf_check(cli, project, env, *, allow_advisory_visual=True, style=None):
    ok, _ = _run_hf_check_detailed(cli, project, env, allow_advisory_visual=allow_advisory_visual, style=style)
    return ok


def render_lanshu(manifest):
    settings = runtime_settings()
    if settings is None:
        raise RuntimeError("蓝书 HyperFrames 运行环境未就绪")
    root, node_cli, browser = settings
    manifest = Path(manifest).resolve()
    spec = json.loads(manifest.read_text(encoding="utf-8"))
    style = spec.get("variant", "editorial")
    if style not in UPSTREAM_STYLES:
        style = "editorial"
    project = prepare_project(manifest, root)
    env = {**safe_environment(), "HYPERFRAMES_BROWSER_PATH": str(browser)}
    cli = [*node_cli, str(root / "node_modules/hyperframes/bin/hyperframes.mjs")]

    try:
        has_custom = (manifest.parent / "custom_beats.js").is_file()
        ok, check_reason = _run_hf_check_detailed(cli, project, env, allow_advisory_visual=not has_custom, style=style)
        if not ok and has_custom:
            # Auto-fallback from LLM-authored custom_beats.js to upgraded rich performed_beats.js
            shutil.copyfile(SOURCES / "performed_beats.js", project / "beats.js")
            meta_path = manifest.parent / "lanshu-render.json"
            if meta_path.is_file():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    meta["beats_source"] = "performed_beats_fallback"
                    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
                except (OSError, ValueError):
                    pass
            ok, check_reason = _run_hf_check_detailed(cli, project, env, allow_advisory_visual=True, style=style)
        if not ok:
            detail = f"（{check_reason}）" if check_reason else ""
            raise RuntimeError(f"蓝书工程未通过 HyperFrames 检查{detail}")

        print("PROGRESS 25", flush=True)
        command = [*cli, "render", "--quality", "looks", "--fps", "30", "--workers", "1",
                   "--crf", "23", "--no-best-effort",
                   "--player-ready-timeout", "90000", "--protocol-timeout", "600000",
                   "-o", str(manifest.parent / "video.mp4")]
        progress = 25
        render = subprocess.Popen(
            command,
            cwd=project,
            env=env,
            stdout=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        prev_sigterm = signal.getsignal(signal.SIGTERM)

        def _on_sigterm(_signum, _frame):
            _kill_pgroup(render)
            raise SystemExit(143)

        try:
            try:
                signal.signal(signal.SIGTERM, _on_sigterm)
            except ValueError:
                pass
            assert render.stdout is not None
            for line in render.stdout:
                print(line, end="", flush=True)
                match = RENDER_PERCENT.match(line)
                if match:
                    current = 25 + 69 * min(100, int(match[1])) // 100
                    if current > progress:
                        progress = current
                        print(f"PROGRESS {progress}", flush=True)
            if render.wait():
                raise subprocess.CalledProcessError(render.returncode, command)
        finally:
            _kill_pgroup(render)
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except ValueError:
                pass
        print("PROGRESS 94", flush=True)
    finally:
        # Automatically reclaim HyperFrames render history snapshots for this project & orphaned jobs
        try:
            cleanup_hyperframes_history_cache(project)
        except Exception:
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    install = subparsers.add_parser("install", help="Install pinned browser-render assets")
    install.add_argument("--browser", type=Path, help="Use an already managed local Chrome binary")
    arguments = parser.parse_args()
    if arguments.action == "install":
        print(install_runtime(arguments.browser))


if __name__ == "__main__":
    main()
