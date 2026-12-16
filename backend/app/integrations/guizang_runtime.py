"""Self-contained Node + Playwright + Chromium + CJK font runtime for Guizang Social Card Skill.

Reuses the existing `<data_dir>/video-runtime/` Node 22 and Chromium browser already provisioned
on production Linux servers (and system Chrome/Node on macOS), auto-installs lightweight
`playwright-core` (without downloading a duplicate browser binary), and ensures crisp local
CJK serif + sans fonts so `template-editorial-card.html` & `template-swiss-card.html` render
at 100% official fidelity without hanging on blocked Google Fonts CDNs.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
from threading import Lock, Thread
from typing import Any

import httpx

LOG = logging.getLogger(__name__)
SKILL_ROOT = Path(__file__).resolve().parents[3] / 'skills' / 'guizang-social-card-skill'
REPO_ROOT = Path(__file__).resolve().parents[3]
RENDER_SCRIPT = SKILL_ROOT / 'scripts' / 'system-render.mjs'

_STATE_LOCK = Lock()
_PROVISIONING = False
_LAST_ERROR: str | None = None

_NOTO_SERIF_URLS = (
    'https://fastly.jsdelivr.net/gh/googlefonts/noto-cjk@main/Serif/SubsetOTF/SC/NotoSerifSC-Regular.otf',
    'https://cdn.jsdelivr.net/gh/googlefonts/noto-cjk@main/Serif/SubsetOTF/SC/NotoSerifSC-Regular.otf',
    'https://raw.githubusercontent.com/googlefonts/noto-cjk/main/Serif/SubsetOTF/SC/NotoSerifSC-Regular.otf',
)
_NOTO_SANS_URLS = (
    'https://fastly.jsdelivr.net/gh/googlefonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf',
    'https://cdn.jsdelivr.net/gh/googlefonts/noto-cjk@main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf',
    'https://raw.githubusercontent.com/googlefonts/noto-cjk/main/Sans/SubsetOTF/SC/NotoSansSC-Bold.otf',
)


def _runtime_base(data_dir: Path | None) -> Path:
    if data_dir:
        return Path(data_dir).resolve() / 'video-runtime'
    env_dir = os.environ.get('ACQUISITION_VIDEO_RUNTIME_DIR')
    if env_dir:
        return Path(env_dir).resolve()
    return (REPO_ROOT / '.data' / 'video-runtime').resolve()


def find_node(data_dir: Path | None = None) -> Path | None:
    base = _runtime_base(data_dir)
    candidates = [
        base / 'node' / 'bin' / 'node',
        Path('/usr/local/bin/node'),
        Path('/opt/homebrew/bin/node'),
        Path('/usr/bin/node'),
    ]
    sys_node = shutil.which('node')
    if sys_node:
        candidates.insert(1, Path(sys_node))
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
    return None


def find_npm(data_dir: Path | None = None) -> Path | None:
    node = find_node(data_dir)
    if node:
        sibling = node.parent / 'npm'
        if sibling.is_file():
            return sibling
    sys_npm = shutil.which('npm')
    return Path(sys_npm) if sys_npm else None


def find_chromium(data_dir: Path | None = None) -> Path | None:
    base = _runtime_base(data_dir)
    candidates: list[Path] = []
    for env_key in ('GUIZANG_CHROMIUM_EXECUTABLE', 'PLAYWRIGHT_CHROMIUM_EXECUTABLE', 'CHROME_PATH'):
        val = (os.environ.get(env_key) or '').strip()
        if val:
            candidates.append(Path(val))

    # Managed browser already downloaded by video_runtime_setup
    browser_dir = base / 'browser'
    if browser_dir.is_dir():
        for name in ('chrome-headless-shell', 'chrome', 'chromium'):
            candidates.extend(sorted(browser_dir.rglob(name)))

    # macOS Chrome / Chromium
    for mac_path in (
        Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'),
        Path('/Applications/Chromium.app/Contents/MacOS/Chromium'),
        Path('/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge'),
    ):
        candidates.append(mac_path)

    # Playwright / HyperFrames user caches
    for cache_root in (Path.home() / '.cache' / 'hyperframes', Path.home() / '.cache' / 'ms-playwright'):
        if cache_root.is_dir():
            for name in ('chrome-headless-shell', 'chrome', 'headless_shell'):
                candidates.extend(sorted(cache_root.rglob(name)))

    # Linux system browsers
    for bin_name in ('chromium', 'chromium-browser', 'google-chrome', 'google-chrome-stable'):
        found = shutil.which(bin_name)
        if found:
            candidates.append(Path(found))
    for fixed in (
        Path('/usr/bin/chromium'),
        Path('/usr/bin/chromium-browser'),
        Path('/usr/bin/google-chrome'),
        Path('/usr/bin/google-chrome-stable'),
    ):
        candidates.append(fixed)

    for cand in candidates:
        try:
            if cand.is_file() and os.access(cand, os.X_OK):
                return cand
        except OSError:
            continue
    return None


def find_playwright_modules(data_dir: Path | None = None) -> Path | None:
    base = _runtime_base(data_dir)
    roots = [
        base / 'guizang' / 'node_modules',
        SKILL_ROOT / 'node_modules',
        REPO_ROOT / 'frontend' / 'node_modules',
    ]
    for root in roots:
        for pkg in ('playwright-core', 'playwright'):
            if (root / pkg / 'package.json').is_file():
                return root
    return None


def find_local_cjk_fonts(data_dir: Path | None = None) -> dict[str, Path]:
    """Return available local CJK font files (`sans`, `serif`) for reliable offline Chromium rendering."""
    base = _runtime_base(data_dir)
    fonts_dir = base / 'fonts'
    found: dict[str, Path] = {}

    sans_candidates = [
        fonts_dir / 'NotoSansSC-Bold.otf',
        Path('/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc'),
        Path('/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc'),
        Path('/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc'),
        Path('/System/Library/Fonts/PingFang.ttc'),
        Path('/System/Library/Fonts/Hiragino Sans GB.ttc'),
        Path('/System/Library/Fonts/STHeiti Medium.ttc'),
    ]
    serif_candidates = [
        fonts_dir / 'NotoSerifSC-Regular.otf',
        Path('/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc'),
        Path('/usr/share/fonts/noto-cjk/NotoSerifCJK-Regular.ttc'),
        Path('/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc'),
        Path('/System/Library/Fonts/Supplemental/Songti.ttc'),
        Path('/System/Library/Fonts/STHeiti Medium.ttc'),
    ]
    for p in sans_candidates:
        if p.is_file():
            found['sans'] = p
            break
    for p in serif_candidates:
        if p.is_file():
            found['serif'] = p
            break
    return found


def _download_font(urls: tuple[str, ...], dest: Path) -> bool:
    if dest.is_file() and dest.stat().st_size > 100_000:
        return True
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + '.tmp')
    for url in urls:
        try:
            with httpx.Client(timeout=httpx.Timeout(30.0, connect=8.0), follow_redirects=True, trust_env=False) as client:
                with client.stream('GET', url) as resp:
                    if not resp.is_success:
                        continue
                    with tmp.open('wb') as f:
                        for chunk in resp.iter_bytes(65536):
                            f.write(chunk)
            if tmp.stat().st_size > 100_000:
                tmp.replace(dest)
                return True
        except Exception:
            continue
        finally:
            tmp.unlink(missing_ok=True)
    return False


def ensure_guizang_runtime(data_dir: Path | None = None) -> dict[str, Any]:
    """Synchronously provision lightweight `playwright-core` + CJK Serif/Sans fonts if missing."""
    global _PROVISIONING, _LAST_ERROR
    with _STATE_LOCK:
        if _PROVISIONING:
            return guizang_runtime_status(data_dir)
        _PROVISIONING = True
    try:
        base = _runtime_base(data_dir)
        node = find_node(data_dir)
        npm = find_npm(data_dir)
        if node and npm and not find_playwright_modules(data_dir):
            gz_dir = base / 'guizang'
            gz_dir.mkdir(parents=True, exist_ok=True)
            pkg_json = gz_dir / 'package.json'
            if not pkg_json.is_file():
                pkg_json.write_text(json.dumps({'name': 'guizang-runtime', 'private': True}, indent=2), encoding='utf-8')
            env = {
                **os.environ,
                'PATH': f'{node.parent}:{os.environ.get("PATH", "")}',
                'PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD': '1',
                'PLAYWRIGHT_BROWSERS_PATH': '0',
            }
            installed = False
            for registry in ('https://registry.npmmirror.com', 'https://registry.npmjs.org'):
                proc = subprocess.run(
                    [str(npm), 'install', '--no-audit', '--no-fund', '--registry', registry, 'playwright-core'],
                    cwd=str(gz_dir),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=90,
                )
                if proc.returncode == 0 and (gz_dir / 'node_modules' / 'playwright-core' / 'package.json').is_file():
                    installed = True
                    break
            if not installed:
                _LAST_ERROR = 'playwright-core 安装失败'

        # Ensure CJK Serif + Sans fonts on Linux where Songti/PingFang aren't preinstalled
        fonts = find_local_cjk_fonts(data_dir)
        fonts_dir = base / 'fonts'
        if 'sans' not in fonts:
            _download_font(_NOTO_SANS_URLS, fonts_dir / 'NotoSansSC-Bold.otf')
        if 'serif' not in fonts:
            _download_font(_NOTO_SERIF_URLS, fonts_dir / 'NotoSerifSC-Regular.otf')
        _LAST_ERROR = None
    except Exception as exc:
        _LAST_ERROR = f'{type(exc).__name__}: {exc}'
        LOG.warning('Guizang runtime provisioning warning: %s', _LAST_ERROR)
    finally:
        with _STATE_LOCK:
            _PROVISIONING = False
    return guizang_runtime_status(data_dir)


def ensure_guizang_runtime_async(data_dir: Path | None = None) -> None:
    if os.environ.get('PYTEST_CURRENT_TEST'):
        return
    status = guizang_runtime_status(data_dir)
    if status['full_ready'] and status['has_serif_font'] and status['has_sans_font']:
        return
    Thread(target=ensure_guizang_runtime, args=(data_dir,), name='guizang-runtime-setup', daemon=True).start()


def guizang_runtime_status(data_dir: Path | None = None) -> dict[str, Any]:
    node = find_node(data_dir)
    chrome = find_chromium(data_dir)
    pw_mods = find_playwright_modules(data_dir)
    fonts = find_local_cjk_fonts(data_dir)
    skill_ok = SKILL_ROOT.is_dir() and RENDER_SCRIPT.is_file()
    full_ready = bool(skill_ok and node and chrome and pw_mods)
    return {
        'engine': 'chromium_official' if full_ready else 'pillow_fallback',
        'full_ready': full_ready,
        'provisioning': _PROVISIONING,
        'node_ready': bool(node),
        'chromium_ready': bool(chrome),
        'playwright_ready': bool(pw_mods),
        'has_serif_font': 'serif' in fonts,
        'has_sans_font': 'sans' in fonts,
        'stage': (
            '完全体已就绪（官方 HTML 模板 + Chromium WebGL + R1–R9 视觉质检）'
            if full_ready
            else ('正在自动初始化 Chromium 渲染运行环境…' if _PROVISIONING else '降级模式（等待 Node / Chromium 就绪）')
        ),
        'error': _LAST_ERROR,
    }


def render_html_with_chromium(
    html_path: Path,
    out_dir: Path,
    *,
    data_dir: Path | None = None,
    timeout: int = 45,
) -> dict[str, Any]:
    """Render an official Guizang HTML deck using Chromium + WebGL + R1-R9 QA checks."""
    node = find_node(data_dir)
    chrome = find_chromium(data_dir)
    pw_mods = find_playwright_modules(data_dir)
    if not (node and chrome and pw_mods and RENDER_SCRIPT.is_file()):
        raise RuntimeError('Guizang Chromium 运行时未就绪')

    env = {
        **os.environ,
        'PATH': f'{node.parent}:{os.environ.get("PATH", "")}',
        'GUIZANG_CHROMIUM_EXECUTABLE': str(chrome),
        'GUIZANG_NODE_MODULES': str(pw_mods),
        'GUIZANG_OFFLINE_FONTS': '1',
    }
    proc = subprocess.run(
        [str(node), str(RENDER_SCRIPT), str(html_path), '--out', str(out_dir), '--offline-fonts'],
        cwd=str(SKILL_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or '').strip()[-400:]
        raise RuntimeError(f'Chromium 渲染失败（rc={proc.returncode}）：{err}')
    lines = [ln.strip() for ln in (proc.stdout or '').splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.startswith('{') and ln.endswith('}'):
            return json.loads(ln)
    raise RuntimeError(f'Chromium 渲染未返回有效结果：{(proc.stdout or "")[-200:]}')
