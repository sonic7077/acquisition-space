"""Stage and render the versioned Lanshu HyperFrames projects."""

import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import wave

if __package__:
    from .video_schemes import render_options
else:
    from video_schemes import render_options


SOURCES = Path(__file__).resolve().parent / "lanshu_upstream"
CLAY_BEATS = SOURCES.parent / "lanshu" / "clay_beats.js"
HF_VERSION = "0.8.81"
UPSTREAM_STYLES = {
    "editorial": "v1-editorial",
    "signal": "v2-signal",
    "notebook": "v3-notebook",
    "paper": "v4-paper",
    "comic": "v5-comic",
    "cinematic": "v6-cinematic",
    "drafting": "v7-drafting",
    "chalkboard": "v8-chalkboard",
    "clay": "v9-clay",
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
    "cinematic": ("geist", "geist-mono"),
    "drafting": ("archivo", "jetbrains", "instrument"),
    "chalkboard": ("kuaile", "long-cang", "patrick"),
    "clay": ("smiley", "kuaile", "geist-mono"),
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
    "hyperframes/bin/hyperframes.mjs", "gsap/dist/gsap.min.js", "three/build/three.module.js",
    "three/build/three.core.js", "three/examples/jsm/geometries/RoundedBoxGeometry.js",
    f"{SMILEY_PACK}/result.css", *(f"{package}/index.css" for package in FONT_PACKS.values()),
)
OUTRO_GAP_SECONDS = 0.15
OUTRO_TAIL_SECONDS = 2.95


def runtime_root():
    path = os.environ.get("ACQUISITION_LANSHU_RUNTIME")
    return Path(path).expanduser().resolve() if path else Path.home() / ".local/share/acquisition-space/lanshu"


def safe_environment():
    env = {
        key: os.environ[key]
        for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME")
        if key in os.environ
    }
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
            or not all(shutil.which(name) for name in ("ffmpeg", "ffprobe"))
            or not CLAY_BEATS.is_file() or not (SOURCES / "performed_beats.js").is_file()):
        return None
    return root, node_command(node, mac_arch), browser


def runtime_ready():
    return runtime_settings() is not None


def style_background(style):
    css = (SOURCES / "kits" / UPSTREAM_STYLES[style] / "kit.css").read_text(encoding="utf-8")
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
        link += '<style>.kit-cap { scale: 1.06; }</style>\n'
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


def make_story(title, captions, storyboard, duration, emphasis=""):
    if not isinstance(captions, list) or not captions or not 0.25 <= duration <= 300:
        raise ValueError("蓝书配音或字幕格式无效")
    focus = tuple(dict.fromkeys(term.strip() for term in re.split(r"[、，,]", emphasis) if term.strip()))
    lines, previous_end = [], 0
    for i, caption in enumerate(captions, 1):
        start, end, text = caption
        if not (math.isfinite(start) and math.isfinite(end) and previous_end <= start < end <= duration + 0.005
                and isinstance(text, str) and text.strip()):
            raise ValueError("蓝书字幕时序无效")
        end = min(end, duration)
        visual = best_beat(storyboard.get("beats", []), start, end)
        words = words_at(text, start, end)
        lines.append({"i": i, "text": text, "start": start, "end": end, "words": words, "visual": visual,
                      "emphasis": [term for term in focus if term in text]})
        previous_end = end
    closing = lines[-1] if len(lines) > 2 else None
    main_lines = lines[:-1] if closing else lines
    size = max(3, math.ceil(len(main_lines) / 5))
    chapters, points, notes = [], [], {}
    for first in range(0, len(main_lines), size):
        group = main_lines[first:first + size]
        n = len(chapters) + 1
        start = group[0]["start"] if first else 0
        tail = (
            main_lines[first + size]["start"]
            if first + size < len(main_lines)
            else (closing["start"] if closing else duration)
        )
        tag = group[0]["visual"].get("label") or group[0]["text"][:12].rstrip("，。；！？")
        key = f"part-{n}"
        chapters.append({"n": n, "key": key, "title": tag[:16], "start": start, "end": tail})
        points.append({"n": n, "title": tag[:12], "text": group[0]["text"][:32]})
        chapter_notes = []
        for line in group:
            line["chapter"] = key
            chapter_notes.append(line["visual"].get("label") or line["text"][:18])
        notes[key] = chapter_notes
    total = round(duration + OUTRO_TAIL_SECONDS, 5)
    story = {
        "title": title, "subtitle": "", "duration": total, "lines": lines, "chapters": chapters,
        "facts": {}, "notes": notes,
        "recap": {"start": round(duration + OUTRO_GAP_SECONDS, 5), "end": total, "center": title[:22],
                  "tagline": lines[-1]["text"][:28], "points": points},
    }
    if closing:
        cue = closing["visual"].get("cue")
        story["end"] = {"line": closing["i"], "start": closing["start"],
                        "emphasis": closing["emphasis"] or ([cue] if cue and cue in closing["text"] else [])}
    return story


def stage_web_dependencies(project, modules, style):
    assets = project / "assets"
    (assets / "vendor").mkdir(parents=True)
    shutil.copyfile(modules / "gsap/dist/gsap.min.js", assets / "vendor/gsap.min.js")
    if style in {"cinematic", "clay"}:
        three = modules / "three"
        dest = assets / "vendor/three"
        shutil.copytree(three / "build", dest / "build")
        shutil.copytree(three / "examples/jsm", dest / "examples/jsm")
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
    name = spec["variant"]
    kit = UPSTREAM_STYLES[name]
    options = render_options(spec.get("prompt", ""))
    storyboard = json.loads((work / "storyboard.json").read_text(encoding="utf-8"))
    narration = work / "narration.wav"
    with wave.open(str(narration), "rb") as audio:
        duration = audio.getnframes() / audio.getframerate()
    captions = json.loads((work / "captions.json").read_text(encoding="utf-8"))
    title = str(spec["title"]).strip()[:48]
    story = make_story(title, captions, storyboard, duration, options.get("emphasis", ""))
    project = work / "lanshu-project"
    font_css = stage_web_dependencies(project, root / "node_modules", name)
    lib = project / "lib"
    shutil.copytree(SOURCES / "kits" / kit, lib / "kit", ignore=shutil.ignore_patterns("index.html"))
    shutil.copyfile(SOURCES / "core.js", lib / "core.js")
    with (lib / "story.js").open("w", encoding="utf-8") as stream:
        for name, value in (("STORY", story), ("ACQUISITION_BEATS", storyboard.get("beats", [])),
                            ("ACQUISITION_OPTIONS", options), ("ACQUISITION_STYLE", kit)):
            stream.write(f"window.{name} = {json.dumps(value, allow_nan=False)};\n")
    style = spec["variant"]
    shutil.copyfile(CLAY_BEATS if style == "clay" else SOURCES / "performed_beats.js", project / "beats.js")
    (project / "assets/acquisition.css").write_text(
        ':root { --acquisition-tone: ' + {"warm": "#b25932", "cool": "#24769c"}.get(options.get("tone"), "currentColor") + '; }'
        '\n.acq-beat-art { pointer-events: none; position: absolute; }'
        '\n.kit-cap > .acq-emphasis { font-weight: 900; text-decoration: underline; '
        'text-underline-offset: .15em; text-decoration-color: var(--kit-accent, #f19953); }', encoding="utf-8")
    html = (SOURCES / "kits" / kit / "index.html").read_text(encoding="utf-8")
    (project / "index.html").write_text(local_html(html, story["duration"], duration, style, font_css,
                                                   options.get("large_captions", False)), encoding="utf-8")
    audio = project / "assets/audio"
    audio.mkdir()
    shutil.copyfile(narration, audio / "narration.wav")
    sound_bed(audio / "sfx.wav", story, options)
    return project


def sound_bed(path, story, options):
    """Add small local cues below voice, without making an external media request."""
    from array import array

    rate = 22050
    duration = story["duration"]
    samples = array("h", [0]) * math.ceil(rate * duration)
    if options.get("music", True):
        for index in range(len(samples)):
            time = index / rate
            phrase = int(time // 2.6)
            hz = (130.81, 110, 146.83, 98)[phrase % 4]
            phase = time % 2.6
            envelope = min(1, phase / .3, (2.6 - phase) / .5, time / .15, (duration - time) / .4)
            samples[index] = round(170 * envelope * (
                math.sin(math.tau * hz * time) + 0.35 * math.sin(math.tau * (1.5 * hz) * time)
            ))
    tone = {"opening": 330, "compare": 440, "steps": 490, "number": 540, "warning": 230, "close": 392}
    for line in story["lines"]:
        visual = line["visual"]
        cue_at = visual.get("cue_at", line["start"])
        index = round(rate * max(line["start"], min(cue_at, line["end"])))
        hz = tone.get(visual.get("kind"), 392)
        for offset in range(min(round(rate * .14), len(samples) - index)):
            time = offset / rate
            decay = min(1, time / .018) * math.exp(-26 * time)
            samples[index + offset] += round(850 * decay * math.sin(math.tau * hz * time))
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(samples.tobytes())


def render_lanshu(manifest):
    settings = runtime_settings()
    if settings is None:
        raise RuntimeError("蓝书 HyperFrames 运行环境未就绪")
    root, node_cli, browser = settings
    manifest = Path(manifest).resolve()
    project = prepare_project(manifest, root)
    env = {**safe_environment(), "HYPERFRAMES_BROWSER_PATH": str(browser)}
    cli = [*node_cli, str(root / "node_modules/hyperframes/bin/hyperframes.mjs")]
    checked = subprocess.run([*cli, "check", "--json", "--samples", "5", "--timeout", "12000"],
                             cwd=project, env=env, capture_output=True, text=True, timeout=90)
    (project / "hyperframes-check.json").write_text(checked.stdout, encoding="utf-8")
    try:
        verified = json.loads(checked.stdout).get("ok") is True
    except (ValueError, AttributeError):
        verified = False
    if checked.returncode or not verified:
        raise RuntimeError("蓝书工程未通过 HyperFrames 检查")
    print("PROGRESS 25", flush=True)
    command = [*cli, "render", "--quality", "looks", "--fps", "30", "--workers", "1",
               "--crf", "23", "--no-best-effort", "-o", str(manifest.parent / "video.mp4")]
    progress = 25
    with subprocess.Popen(command, cwd=project, env=env, stdout=subprocess.PIPE, text=True) as render:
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
    print("PROGRESS 94", flush=True)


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
