"""Compose local Chanjing presenter footage with the pinned FrameVideo CLI."""

import argparse
import fcntl
from functools import lru_cache
from html import escape
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

if __package__:
    from .video_media_utils import (COVER_SIZES, FFMPEG, LOCAL_MP4, CompositionError,
                                    build_covers, font, palette, probe, rows, square_scale)
    from .pixel_video import display_text, read_caption_rows
    from .video_schemes import render_options
else:
    from video_media_utils import (COVER_SIZES, FFMPEG, LOCAL_MP4, CompositionError,
                                   build_covers, font, palette, probe, rows, square_scale)
    from pixel_video import display_text, read_caption_rows
    from video_schemes import render_options


VERSION = '0.0.13'
GSAP_VERSION = '3.14.2'
FPS = 24
SIZES = {'9:16': (720, 1280), '16:9': (1280, 720)}
CLI_PACKAGE = Path('toolchain/node_modules/@framevideo/cli')
GSAP = Path('toolchain/node_modules/gsap/dist/gsap.min.js')
MAX_VIDEO_BYTES = 100 * 1024**2
TEMPLATE_FILES = ('index.html', 'framevideo.json', 'package.json')
SYSTEM_BROWSERS = (
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium',
)


def runtime_dir():
    return Path(os.environ.get('FRAMEVIDEO_RUNTIME_DIR', Path.home() / '.local/share/acquisition-space/framevideo')).expanduser().resolve()


def _run(args, *, timeout=40, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True,
                          text=True, errors='replace', timeout=timeout).stdout


@lru_cache(maxsize=1)
def _node_command():
    # A translated parent such as the installed uv binary can otherwise start the
    # universal Node executable as x86_64 and fail to load native render libraries.
    if sys.platform == 'darwin':
        machine = subprocess.run(['/usr/sbin/sysctl', '-n', 'hw.optional.arm64'],
                                 capture_output=True, text=True, timeout=5)
        if machine.stdout.strip() == '1':
            return ['/usr/bin/arch', '-arm64']
    return []


def _browser():
    candidates = (
        os.environ.get('FRAMEVIDEO_BROWSER_PATH'),
        *SYSTEM_BROWSERS,
        *(shutil.which(name) for name in ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser')),
    )
    return next((str(Path(path).expanduser().resolve()) for path in candidates
                 if path and Path(path).expanduser().is_file() and os.access(Path(path).expanduser(), os.X_OK)), None)


def _check_host():
    if not all(shutil.which(tool) for tool in ('node', 'ffmpeg', 'ffprobe')):
        raise CompositionError('FrameVideo 需要 Node.js 22、FFmpeg 和 FFprobe')
    node = _run([*_node_command(), 'node', '--version'], timeout=5)
    if not (version := re.match(r'v(\d+)\.', node)) or int(version[1]) < 22:
        raise CompositionError('FrameVideo 需要 Node.js 22 或更新版本')
    if not _browser():
        raise CompositionError('FrameVideo 需要可用的 Chrome 或 Chromium')
    font(24)


def _check_cli(root):
    package = root / CLI_PACKAGE
    if not (package / 'dist/cli.js').is_file():
        raise CompositionError('本机还未安装 FrameVideo CLI')
    if json.loads((package / 'package.json').read_text(encoding='utf-8')).get('version') != VERSION:
        raise CompositionError(f'FrameVideo CLI 版本应为 {VERSION}，请重新安装')
    gsap = root / GSAP
    if not gsap.is_file() or json.loads((gsap.parents[1] / 'package.json').read_text(encoding='utf-8')).get('version') != GSAP_VERSION:
        raise CompositionError('FrameVideo 缺少固定版本的本地时间轴组件，请重新安装')
    try:
        _run([*_node_command(), 'node', '-e', 'require(process.argv[1])',
              str(root / 'toolchain/node_modules/sharp')], timeout=5)
    except subprocess.SubprocessError as exc:
        raise CompositionError('FrameVideo 的本地图像组件无法加载，请重新安装') from exc


def _check_runtime(root):
    _check_cli(root)
    if not all((root / 'template' / name).is_file() for name in TEMPLATE_FILES):
        raise CompositionError('FrameVideo 空白项目未初始化，请重新安装')
    _check_host()


def status():
    try:
        _check_runtime(runtime_dir())
    except CompositionError as exc:
        return {'ready': False, 'version': VERSION, 'reason': str(exc)}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {'ready': False, 'version': VERSION, 'reason': '无法检查 FrameVideo 本机环境'}
    return {'ready': True, 'version': VERSION, 'reason': ''}


def _cli(root, cwd, *args, timeout=40):
    browser = _browser()
    if not browser:
        raise CompositionError('FrameVideo 需要可用的 Chrome 或 Chromium')
    env = {key: os.environ[key] for key in ('PATH', 'HOME', 'TMPDIR', 'LANG', 'LC_ALL') if key in os.environ}
    env.update(CI='1', FRAMEVIDEO_BROWSER_PATH=browser, FRAMEVIDEO_NO_UPDATE_CHECK='1', FRAMEVIDEO_NO_AUTO_INSTALL='1')
    # 0.0.13 skips its registry update lookup in JSON mode. All media and fonts are local.
    return _run([*_node_command(), 'node', str(root / CLI_PACKAGE / 'dist/cli.js'), *args, '--json'],
                cwd=cwd, env=env, timeout=timeout)


def install():
    _check_host()
    if not shutil.which('npm'):
        raise CompositionError('安装 FrameVideo CLI 需要 npm')
    root = runtime_dir()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / '.install.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            _check_cli(root)
        except (CompositionError, OSError, ValueError):
            with TemporaryDirectory(prefix='.install-', dir=root) as scratch:
                stage = Path(scratch)
                prefix = stage / 'toolchain'
                global_config = stage / 'npm-global.conf'
                global_config.touch()
                _run([*_node_command(), 'npm', 'install', '--prefix', str(prefix), '--cache', str(root / 'npm-cache'),
                      '--userconfig=/dev/null', f'--globalconfig={global_config}', '--registry=https://registry.npmjs.org',
                      '--save-exact', '--ignore-scripts', '--no-audit', '--no-fund', f'@framevideo/cli@{VERSION}',
                      f'gsap@{GSAP_VERSION}'], cwd=stage, timeout=240)
                _check_cli(stage)
                shutil.rmtree(root / 'toolchain', ignore_errors=True)
                prefix.replace(root / 'toolchain')
        if not all((root / 'template' / name).is_file() for name in TEMPLATE_FILES):
            with TemporaryDirectory(prefix='.scaffold-', dir=root) as scratch:
                _cli(root, scratch, 'init', 'template', '--example', 'blank', '--skip-skills', '--non-interactive')
                shutil.rmtree(root / 'template', ignore_errors=True)
                (Path(scratch) / 'template').replace(root / 'template')
        _check_runtime(root)
    return status()


def _narration_format(path):
    try:
        raw = _run(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file', '-f', 'wav',
                    '-show_streams', '-show_format', '-of', 'json', str(path)], timeout=15)
        stream, = json.loads(raw)['streams']
        seconds = float(stream['duration'])
        rate, channels = int(stream['sample_rate']), stream['channels']
    except (subprocess.SubprocessError, OSError, KeyError, TypeError, ValueError) as exc:
        raise CompositionError('无法读取数字人 WAV 配音') from exc
    if (stream.get('codec_type') != 'audio' or not stream.get('codec_name', '').startswith('pcm_')
            or channels not in (1, 2) or rate not in (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000, 64000, 88200, 96000)):
        raise CompositionError('数字人 WAV 配音格式无法用于成片')
    if not 0.25 <= seconds <= 300:
        raise CompositionError('配音时长必须在 0.25 秒至 5 分钟之间')
    return seconds, (rate, channels)


def _source_video(source, seconds):
    if not source.is_file() or not 0 < source.stat().st_size <= MAX_VIDEO_BYTES:
        raise CompositionError('无法读取数字人视频')
    report = probe(source)
    pictures = [stream for stream in report['streams'] if stream['codec_type'] == 'video']
    if len(pictures) != 1 or pictures[0].get('disposition', {}).get('attached_pic'):
        raise CompositionError('数字人视频应包含一路人物画面')
    picture = pictures[0]
    if not all(64 <= picture[side] <= 4096 for side in ('width', 'height')):
        raise CompositionError('数字人视频分辨率超出合成范围')
    length = float(picture.get('duration') or report['format']['duration'])
    if not math.isfinite(length) or length <= 0 or abs(length - seconds) > 2.0:
        raise CompositionError('数字人视频与配音的时长相差超过 2 秒')
    return picture


def _prepare_picture(source, output, size, frames):
    # Square pixels and an intra-source frame hold keep the original display shape and all four corners.
    graph = f'setpts=PTS-STARTPTS,fps={FPS},{square_scale(*size)},tpad=stop_mode=clone:stop_duration=2.1'
    _run([*FFMPEG, '-xerror', *LOCAL_MP4, '-threads', '2', '-i', str(source), '-map', '0:v:0',
          '-vf', graph, '-an', '-frames:v', str(frames), '-pix_fmt', 'yuv420p', '-c:v', 'libx264',
          '-threads', '2', '-preset', 'veryfast', '-crf', '16', '-movflags', '+faststart', str(output)], timeout=120)


def _composition(size, frames, title, colors, captions, large_captions):
    width, height = size
    # Quantize down so the renderer's ceil(duration × fps) cannot add a frame.
    seconds = (frames * 100_000_000 // FPS) / 100_000_000
    paper, ink, accent = colors
    title_markup = '<br>'.join(escape(line) for line in rows(title, font(32), width - 112, 2))
    font_size = 36 if large_captions else 29
    cue_lines = [(start, end, rows(text, font(font_size), width - 135, 3)) for start, end, text in captions]
    # The CLI compares end and start as floats with no tolerance. Leave one
    # unit at the emitted precision so adjacent cues cannot appear to overlap.
    caption_markup = '\n'.join(
        f'<p id="caption-{index}" class="caption clip" data-start="{start:.8f}" '
        f'data-duration="{max(0.00000001, end - start - 0.00000001):.8f}" data-track-index="2">'
        + '<br>'.join(escape(line) for line in lines) + '</p>'
        for index, (start, end, lines) in enumerate(cue_lines)
    )
    max_cue_lines = max((len(lines) for _, _, lines in cue_lines), default=0)
    bottom = 38 + math.ceil(1.5 * font_size * max_cue_lines)
    return f'''<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width={width}, height={height}">
  <title>{escape(title)}</title>
  <script src="assets/gsap.min.js"></script>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; background: {paper}; color: {ink}; font-family: sans-serif; }}
    #main {{ position: relative; width: {width}px; height: {height}px; overflow: hidden; }}
    h1 {{ position: absolute; top: 28px; left: 36px; right: 36px; margin: 0; font-size: 32px;
      line-height: 1.5; padding-left: 16px; border-left: 5px solid {accent}; overflow-wrap: anywhere; }}
    #presenter {{ position: absolute; top: 140px; left: 36px; width: {width - 72}px;
      height: {height - 140 - bottom}px; object-fit: contain; background: {ink}; }}
    .caption {{ position: absolute; bottom: 22px; left: 52px; right: 52px; margin: 0;
      font-size: {font_size}px; line-height: 1.5; font-weight: 600; text-align: center; overflow-wrap: anywhere; }}
  </style>
</head>
<body>
  <main id="main" data-composition-id="main" data-start="0" data-duration="{seconds:.8f}"
      data-width="{width}" data-height="{height}">
    <h1>{title_markup}</h1>
    <video id="presenter" class="clip" data-start="0" data-duration="{seconds:.8f}" data-track-index="1"
        src="assets/presenter.mp4" muted playsinline></video>
    {caption_markup}
  </main>
  <script>
    window.__timelines = window.__timelines || {{}};
    const timeline = gsap.timeline({{ paused: true }});
    timeline.to({{}}, {{ duration: {seconds:.8f} }});
    window.__timelines.main = timeline;
  </script>
</body>
</html>
'''


def _mux_audio(picture, narration, movie):
    _run([*FFMPEG, '-xerror', *LOCAL_MP4, '-i', str(picture), '-protocol_whitelist', 'file', '-f', 'wav',
          '-i', str(narration), '-map', '0:v:0', '-map', '1:a:0', '-c:v', 'copy', '-c:a', 'aac',
          '-b:a', '96k', '-movflags', '+faststart', str(movie)], timeout=60)


def _validate_project(root, project):
    for args in (('lint',), ('validate',), ('inspect', '--samples', '3')):
        try:
            _cli(root, project, *args)
        except subprocess.SubprocessError as exc:
            raise CompositionError(f'FrameVideo {args[0]} 未通过') from exc


def _verify(movie, size, seconds, audio_format):
    report = probe(movie)
    video = [stream for stream in report['streams'] if stream['codec_type'] == 'video']
    audio = [stream for stream in report['streams'] if stream['codec_type'] == 'audio']
    if (len(video) != 1 or len(audio) != 1 or (video[0]['width'], video[0]['height']) != size
            or video[0]['codec_name'] != 'h264' or audio[0]['codec_name'] != 'aac'
            or (int(audio[0]['sample_rate']), audio[0]['channels']) != audio_format
            or abs(float(audio[0]['duration']) - seconds) > 0.002
            or abs(float(report['format']['duration']) - seconds) > 2 / FPS):
        raise CompositionError('FrameVideo 成片的画幅、音轨或时长未通过校验')
    if movie.stat().st_size > MAX_VIDEO_BYTES:
        raise CompositionError('FrameVideo 成片超过 100 MB')
    _run([*FFMPEG, '-xerror', *LOCAL_MP4, '-threads', '2', '-i', str(movie), '-map', '0:v:0',
          '-map', '0:a:0', '-f', 'null', '-'], timeout=150)


def render(job_dir):
    root = runtime_dir()
    _check_runtime(root)
    folder = Path(job_dir).resolve()
    spec = json.loads((folder / 'job.json').read_text(encoding='utf-8'))
    source, narration = folder / 'presenter-source.mp4', folder / 'narration.wav'
    seconds, audio_format = _narration_format(narration)
    picture = _source_video(source, seconds)
    aspect = spec.get('aspect_ratio') or ('9:16' if picture['height'] >= picture['width'] else '16:9')
    if aspect not in SIZES:
        raise CompositionError('FrameVideo 成片比例应为 9:16 或 16:9')
    size = SIZES[aspect]
    frames = math.ceil(seconds * FPS)
    title = display_text(spec['title'])
    options = render_options(spec.get('prompt') or '')
    colors = palette(options.get('tone'))
    cover_text = display_text(options.get('cover') or spec.get('cover') or title)
    cue_path = folder / 'captions.json'
    captions = read_caption_rows(cue_path, seconds) if cue_path.is_file() else []
    print('PROGRESS 8', file=sys.stderr, flush=True)
    with TemporaryDirectory(prefix='.framevideo-', dir=folder) as scratch:
        work = Path(scratch)
        project = work / 'project'
        project.mkdir()
        for name in TEMPLATE_FILES:
            shutil.copyfile(root / 'template' / name, project / name)
        (project / 'assets').mkdir()
        shutil.copyfile(root / GSAP, project / 'assets/gsap.min.js')
        local_video = project / 'assets/presenter.mp4'
        _prepare_picture(source, local_video, size, frames)
        (project / 'index.html').write_text(
            _composition(size, frames, title, colors, captions, options.get('large_captions')), encoding='utf-8',
        )
        print('PROGRESS 25', file=sys.stderr, flush=True)
        _validate_project(root, project)
        print('PROGRESS 40', file=sys.stderr, flush=True)
        silent_video = work / 'render.mp4'
        _cli(root, project, 'render', '--strict', '--quiet', '--fps', str(FPS), '--workers', '1',
             '--no-browser-gpu', '--output', str(silent_video), timeout=max(180, 14 * seconds))
        print('PROGRESS 85', file=sys.stderr, flush=True)
        movie = work / 'video.mp4'
        _mux_audio(silent_video, narration, movie)
        _verify(movie, size, seconds, audio_format)
        output_covers = () if spec.get('external_covers') else tuple(COVER_SIZES)
        if output_covers:
            build_covers(local_video, work, cover_text, seconds, colors)
        for name in ('video.mp4', *output_covers):
            (work / name).replace(folder / name)
    print('PROGRESS 100', file=sys.stderr, flush=True)
    result = {'video': 'video.mp4', 'width': size[0], 'height': size[1],
              'duration': seconds, 'framevideo_version': VERSION}
    if output_covers:
        result.update(cover_portrait='cover-portrait.png', cover_landscape='cover-landscape.png')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('status')
    commands.add_parser('install')
    commands.add_parser('render').add_argument('--job-dir', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == 'render':
            result = render(args.job_dir)
        else:
            result = install() if args.command == 'install' else status()
    except CompositionError as exc:
        sys.exit(str(exc))
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f'FrameVideo {args.command} 失败（{type(exc).__name__}）')
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get('ready', True) else 1


if __name__ == '__main__':
    sys.exit(main())
