"""Static security validator & headless Chromium smoke checker for Tier-2 Flat Canvas 2D scenes."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from typing import Any

from PIL import Image, ImageChops, ImageStat

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "scripts" / "flat_upstream" / "engine"
BROWSER_LAUNCH = ROOT / "scripts" / "markmap_upstream" / "scripts" / "browser_launch.mjs"

MIN_SCENE_CHARS = 200
MAX_SCENE_CHARS = 48_000

_FENCE_RE = re.compile(r"^\s*```(?:javascript|js)?\s*\n(.*?)\n```\s*$", re.DOTALL | re.IGNORECASE)

_JS_COMMENT_OR_STRING_RE = re.compile(
    r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:\\.|[^`\\])*`|//[^\n]*|/\*[\s\S]*?\*/"
)


def _strip_js_comments_keep_strings(code: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        tok = match.group(0)
        if tok.startswith("//") or tok.startswith("/*"):
            return " "
        return tok
    return _JS_COMMENT_OR_STRING_RE.sub(_repl, code)


_FORBIDDEN_CANVAS_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bfetch\s*\(", re.I), "禁止网络请求 fetch"),
    (re.compile(r"\bXMLHttpRequest\b|\bWebSocket\b|\bEventSource\b|\bsendBeacon\b"), "禁止网络通信对象"),
    (re.compile(r"https?://", re.I), "禁止外链 URL"),
    (re.compile(r"\bdocument\b"), "禁止直接操作 DOM/document"),
    (re.compile(r"\blocation\b|\bnavigator\b|\blocalStorage\b|\bsessionStorage\b|\bindexedDB\b|\bcookie\b"), "禁止访问浏览器环境与存储"),
    (re.compile(r"\bglobalThis\b|\bopener\b"), "禁止访问顶层全局对象"),
    (
        re.compile(
            r"(?<![.\w$])(?:self|parent|top|frames)\s*"
            r"(?:\.\s*(?:window|document|location|top|parent|self|frames|opener|eval|Function|fetch|localStorage|sessionStorage|cookie|postMessage)\b|\[\s*['\"])"
        ),
        "禁止访问顶层全局对象",
    ),
    (re.compile(r"\bwindow\s*\.\s*(?!FlatCanvasScene\b)[A-Za-z_$]"), "window 仅允许赋值 window.FlatCanvasScene"),
    (re.compile(r"\bwindow\s*\["), "禁止通过索引访问 window"),
    (re.compile(r"\beval\s*\(|\bnew\s+Function\b|\bFunction\s*\("), "禁止动态执行代码 eval/Function"),
    (re.compile(r"\bimport\s*\(|\bimport\s+[\w{*'\"]|\bexport\s+|\brequire\s*\("), "禁止模块导入导出"),
    (re.compile(r"\bprocess\b|\bchild_process\b|\bWorker\b|\bSharedWorker\b|\bimportScripts\b"), "禁止进程或 Worker 调用"),
    (re.compile(r"__proto__|\bprototype\b|\bconstructor\b|\bProxy\b|\bReflect\b"), "禁止原型链与反射访问"),
    (re.compile(r"\bMath\s*\.\s*random\b|\bDate\b|\bperformance\s*\.\s*now\b"), "禁止非确定性时间/随机数"),
    (re.compile(r"\bsetTimeout\b|\bsetInterval\b|\brequestAnimationFrame\b|\bqueueMicrotask\b"), "禁止异步定时器"),
    (re.compile(r"<script|innerHTML|outerHTML|insertAdjacentHTML|srcdoc|javascript:", re.I), "禁止 HTML 注入"),
)


def strip_js_fence(raw: str) -> str:
    text = str(raw or "").strip()
    m = _FENCE_RE.match(text)
    if m:
        return m.group(1).strip()
    return text


def validate_flat_canvas_js(code: str, *, check_node_syntax: bool = True) -> tuple[bool, str]:
    """Strictly verify an LLM-authored Tier-2 Flat Canvas 2D scene script before browser execution."""
    cleaned = strip_js_fence(code)
    if not cleaned or len(cleaned) < MIN_SCENE_CHARS:
        return False, "画布动画脚本过短，内容不完整"
    if len(cleaned) > MAX_SCENE_CHARS:
        return False, "画布动画脚本超出长度上限（48KB）"
    if "window.FlatCanvasScene" not in cleaned:
        return False, "缺少 window.FlatCanvasScene = function(api) { ... } 入口定义"
    if not re.search(r"\brender\s*(\(|:)", cleaned) and "=>" not in cleaned:
        return False, "缺少 render(t) 渲染函数"
    scan_target = _strip_js_comments_keep_strings(cleaned)
    for pat, reason in _FORBIDDEN_CANVAS_PATTERNS:
        if pat.search(scan_target):
            return False, f"安全与确定性校验未通过：{reason}"

    if check_node_syntax:
        node_bin = shutil.which("node")
        if not node_bin:
            try:
                from scripts.flat_runtime import markmap_runtime_settings
                settings = markmap_runtime_settings()
                if settings and settings[1]:
                    node_bin = str(settings[1][0])
            except Exception:
                node_bin = None
        if node_bin:
            with TemporaryDirectory(prefix="flat-canvas-syntax-") as tmp:
                probe = Path(tmp) / "scene.js"
                probe.write_text(cleaned, encoding="utf-8")
                res = subprocess.run(
                    [node_bin, "--check", str(probe)],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                if res.returncode != 0:
                    err_line = ((res.stderr or "") + "\n" + (res.stdout or "")).strip().splitlines()
                    detail = err_line[-1][:140] if err_line else "语法错误"
                    return False, f"JavaScript 语法校验失败：{detail}"
    return True, "ok"


def _analyze_preview_frames(frames: list[dict[str, Any]]) -> tuple[bool, list[dict[str, Any]], str]:
    analyzed: list[dict[str, Any]] = []
    thumbs: list[Image.Image] = []
    for item in frames:
        fpath = Path(str(item.get("path") or ""))
        if not fpath.is_file():
            continue
        with Image.open(fpath) as im:
            rgb = im.convert("RGB")
            gray = rgb.convert("L")
            stat = ImageStat.Stat(gray)
            mean_luma = round(float(stat.mean[0]), 2)
            std_luma = round(float(stat.stddev[0]), 2)
            thumbs.append(rgb.resize((160, 90), Image.Resampling.BILINEAR))
        analyzed.append({
            "time": round(float(item.get("time") or 0.0), 2),
            "path": str(fpath),
            "mean_luma": mean_luma,
            "std_luma": std_luma,
        })
    if not analyzed:
        return False, [], "预检未生成任何画面帧"

    blank = [f for f in analyzed if f["std_luma"] < 5.5 or f["mean_luma"] < 5.0 or f["mean_luma"] > 251.0]
    if blank:
        return False, analyzed, f"第 {blank[0]['time']}s 帧出现白屏、黑屏或纯色无内容"

    if len(thumbs) >= 2:
        diffs: list[float] = []
        for a, b in zip(thumbs, thumbs[1:]):
            diff_im = ImageChops.difference(a, b)
            diff_stat = ImageStat.Stat(diff_im)
            diffs.append(sum(diff_stat.mean) / 3.0)
        if max(diffs) < 1.2:
            return False, analyzed, "全片多时间点画面几乎静止不动，缺少随口播推进的动画变化"

    return True, analyzed, "ok"


def smoke_check_flat_canvas(
    scene_js: str,
    *,
    duration: float,
    subtitles: list[list],
    title: str = "",
    chapters: list[dict[str, Any]] | None = None,
    cuts: list[dict[str, Any]] | None = None,
    owner_persona: dict[str, str] | None = None,
    out_dir: Path | None = None,
    sample_times: list[float] | None = None,
) -> dict[str, Any]:
    """Run static validation + real headless Chromium 5-frame smoke render of a Tier-2 Flat Canvas scene."""
    cleaned = strip_js_fence(scene_js)
    ok, reason = validate_flat_canvas_js(cleaned, check_node_syntax=True)
    if not ok:
        return {"ok": False, "reason": reason, "errors": [reason], "frames": []}

    from scripts.flat_runtime import _build_local_font_css, markmap_runtime_settings, runtime_ready
    from scripts.lanshu_runtime import safe_environment

    settings = markmap_runtime_settings()
    if settings is None or not runtime_ready():
        return {"ok": False, "reason": "平涂矢量浏览器渲染环境未就绪", "errors": ["runtime_not_ready"], "frames": []}
    mm_root, node_cli, browser, _ = settings

    dur = max(2.0, float(duration or 10.0))
    if sample_times:
        times = [round(max(0.15, min(dur - 0.15, float(t))), 2) for t in sample_times[:7]]
    else:
        times = [round(max(0.15, min(dur - 0.15, dur * f)), 2) for f in (0.08, 0.28, 0.50, 0.72, 0.90)]

    with TemporaryDirectory(prefix="flat-canvas-smoke-") as tmp_root:
        stage = Path(tmp_root) / "stage"
        stage.mkdir(parents=True, exist_ok=True)
        eng = stage / "engine"
        eng.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ENGINE_DIR / "flat_canvas_host.html", stage / "index.html")
        shutil.copyfile(ENGINE_DIR / "flat_canvas_host.js", eng / "flat_canvas_host.js")
        shutil.copyfile(ENGINE_DIR / "smoke_flat_canvas.mjs", eng / "smoke_flat_canvas.mjs")
        shutil.copyfile(BROWSER_LAUNCH, eng / "browser_launch.mjs")
        (stage / "node_modules").symlink_to(mm_root / "node_modules")
        (stage / "fonts.css").write_text(_build_local_font_css(stage), encoding="utf-8")
        (stage / "scene.js").write_text(cleaned, encoding="utf-8")
        cfg = {
            "duration": round(dur, 3),
            "title": str(title or "")[:40],
            "subtitles": subtitles or [],
            "chapters": chapters or [],
            "cuts": cuts or [],
            "persona": owner_persona if isinstance(owner_persona, dict) else None,
        }
        (stage / "canvas_config.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

        preview_dir = Path(out_dir).resolve() if out_dir is not None else (Path(tmp_root) / "previews")
        preview_dir.mkdir(parents=True, exist_ok=True)

        env = {
            **safe_environment(),
            "MARKMAP_BROWSER_PATH": str(browser),
            "NODE_PATH": str(mm_root / "node_modules"),
        }
        cmd = [
            *node_cli,
            str(eng / "smoke_flat_canvas.mjs"),
            "--dir", str(stage),
            "--out-dir", str(preview_dir),
            "--times", ",".join(str(t) for t in times),
        ]
        try:
            proc = subprocess.run(cmd, cwd=stage, env=env, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            return {"ok": False, "reason": "画布预检超时（>60s），请精简绘制复杂度", "errors": ["timeout"], "frames": []}

        parsed = None
        for line in reversed((proc.stdout or "").splitlines()):
            s = line.strip()
            if s.startswith("{") and s.endswith("}"):
                try:
                    parsed = json.loads(s)
                    break
                except ValueError:
                    pass

        if proc.returncode != 0 or not isinstance(parsed, dict) or not parsed.get("ok"):
            errs = (parsed.get("errors") if isinstance(parsed, dict) else None) or []
            err_msg = "; ".join(str(e)[:140] for e in errs[:3]) or ((proc.stderr or proc.stdout or "").strip()[-260:]) or "画布脚本运行报错"
            return {"ok": False, "reason": f"浏览器画布运行异常：{err_msg}", "errors": errs or [err_msg], "frames": []}

        frames_ok, analyzed, frame_reason = _analyze_preview_frames(parsed.get("frames") or [])
        if not frames_ok:
            return {"ok": False, "reason": frame_reason, "errors": [frame_reason], "frames": analyzed}
        return {"ok": True, "reason": "ok", "errors": [], "frames": analyzed}
