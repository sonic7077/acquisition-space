"""Drive a single authorized portrait with a locked narration using local SadTalker.

The runtime lives outside the repository. No model, package, or media is
downloaded by this script. An installation is ready only after an offline pilot.
"""

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

from PIL import Image, ImageOps


ENGINE_REVISION = 'cd4c0465ae0b54a6f85af57f5c65fec9fe23e7f8'
MAX_NARRATION_SECONDS = 60
MAX_PORTRAIT_DIMENSION = 4096
MAX_SEGMENT_BYTES = 100 * 1024 * 1024
MAX_INFERENCE_SECONDS = 1500
RUNTIME_FILES = (
    'venv/bin/python',
    'SadTalker/inference.py',
    'SadTalker/src/config/facerender_still.yaml',
    'checkpoints/SadTalker_V0.0.2_256.safetensors',
    'checkpoints/mapping_00109-model.pth.tar',
    'weights/alignment_WFLW_4HG.pth',
    'weights/detection_Resnet50_Final.pth',
)

# To keep inference offline, block Internet socket access from the pinned
# engine and dependencies. Audio/video subprocesses use only controlled files.
_ENGINE_ENTRY = '''
import runpy, socket, sys

def deny_internet(event, args):
    if event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
        raise PermissionError("Local presenter inference cannot resolve remote names")
    if event in ("socket.connect", "socket.sendto") and args[0].family in (socket.AF_INET, socket.AF_INET6):
        raise PermissionError("Local presenter inference cannot connect to a network")

sys.addaudithook(deny_internet)
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).parent))
import torch
torch.set_num_threads(4)
torch.set_num_interop_threads(1)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
'''


class PortraitRuntimeError(Exception):
    pass


def runtime_dir():
    return Path.home() / '.local/share/acquisition-space/lanshu-presenter'


def _installed(root):
    try:
        return (bool(shutil.which('ffmpeg') and shutil.which('ffprobe'))
                and os.access(root / RUNTIME_FILES[0], os.X_OK)
                and all((root / rel).is_file() and (root / rel).stat().st_size > 0 for rel in RUNTIME_FILES))
    except OSError:
        return False


def ready():
    root = runtime_dir()
    try:
        return _installed(root) and (root / '.ready').read_bytes().strip() == ENGINE_REVISION.encode()
    except OSError:
        return False


def _make_portrait(source, output):
    try:
        with Image.open(source, formats=('JPEG', 'PNG')) as photo:
            if (not 128 <= min(photo.size) or max(photo.size) > MAX_PORTRAIT_DIMENSION
                    or getattr(photo, 'is_animated', False)):
                raise ValueError('invalid portrait dimensions')
            image = ImageOps.exif_transpose(photo).convert('RGB')
            image.thumbnail((640, 640), Image.Resampling.LANCZOS)
            # SadTalker's full-frame encoder requires even dimensions.
            width, height = image.size
            image.crop((0, 0, width // 2 * 2, height // 2 * 2)).save(output, format='PNG')
    except (OSError, ValueError, Image.DecompressionBombError):
        raise PortraitRuntimeError('肖像应为清晰的单人 JPG 或 PNG 照片') from None


def _narration_seconds(audio):
    try:
        with wave.open(str(audio), 'rb') as stream:
            seconds = stream.getnframes() / stream.getframerate()
            if (stream.getnchannels() != 1 or stream.getsampwidth() != 2
                    or not 8_000 <= stream.getframerate() <= 48_000):
                raise ValueError('invalid PCM audio')
    except (OSError, EOFError, ValueError, wave.Error):
        raise PortraitRuntimeError('数字人口播只支持已生成的单声道 WAV 配音') from None
    if not 0.25 <= seconds <= MAX_NARRATION_SECONDS:
        raise PortraitRuntimeError(f'本机数字人口播配音须为 0.25 至 {MAX_NARRATION_SECONDS} 秒，请缩短稿件后重试')
    return seconds


def _run(command, *, timeout, diagnostics=False, **kwargs):
    try:
        return subprocess.run(command, check=True, timeout=timeout, stdin=subprocess.DEVNULL, **kwargs)
    except (OSError, subprocess.SubprocessError) as error:
        if diagnostics:
            details = getattr(error, 'stderr', b'') or b''
            print(details[-2500:].decode('utf-8', errors='replace').strip() or str(error), file=sys.stderr)
        raise PortraitRuntimeError('本机数字人生成失败，请检查运行环境和肖像是否清晰') from None


def _infer(root, work, photo, audio, diagnostics=False):
    (work / 'gfpgan').mkdir()
    (work / 'gfpgan/weights').symlink_to(root / 'weights', target_is_directory=True)
    # Use short, controlled input and result paths because upstream has legacy
    # shell-based FFmpeg calls. Never pass an uploaded filename to its commands.
    (work / 'result').mkdir()
    env = {
        'PATH': os.environ.get('PATH', os.defpath),
        'IMAGEIO_FFMPEG_EXE': shutil.which('ffmpeg'),
        'PYTHONNOUSERSITE': '1',
        'TORCH_HOME': str(root / 'torch'),
        'NUMBA_CACHE_DIR': str(root / 'numba'),
        'OMP_NUM_THREADS': '4',
        'OPENBLAS_NUM_THREADS': '4',
        'VECLIB_MAXIMUM_THREADS': '4',
    }
    streams = {'capture_output': True} if diagnostics else {'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}
    _run([
        str(root / 'venv/bin/python'), '-c', _ENGINE_ENTRY, str(root / 'SadTalker/inference.py'),
        '--source_image', photo.name, '--driven_audio', audio.name,
        '--checkpoint_dir', str(root / 'checkpoints'), '--result_dir', 'result',
        '--size', '256', '--preprocess', 'full', '--still', '--cpu', '--batch_size', '1',
    ], cwd=work, env=env, timeout=MAX_INFERENCE_SECONDS, diagnostics=diagnostics, **streams)
    results = list((work / 'result').glob('*.mp4'))
    if len(results) != 1:
        raise PortraitRuntimeError('没有生成数字人人物片段，请换一张脸部清晰的肖像')
    return results[0]


def _video_seconds(video):
    probe = _run([
        'ffprobe', '-v', 'error', '-protocol_whitelist', 'file', '-format_whitelist', 'mov',
        '-select_streams', 'v:0', '-show_entries', 'stream=duration', '-of', 'json', str(video),
    ], timeout=15, capture_output=True)
    try:
        seconds = float(json.loads(probe.stdout)['streams'][0]['duration'])
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError('invalid duration')
        return seconds
    except (KeyError, IndexError, TypeError, ValueError):
        raise PortraitRuntimeError('数字人人物片段不可用') from None


def _video_has_motion(video):
    frames = _run([
        'ffmpeg', '-v', 'error', '-nostdin', '-protocol_whitelist', 'file', '-format_whitelist', 'mov',
        '-i', str(video), '-map', '0:v:0', '-vf', 'fps=8,scale=128:128:flags=area,format=gray',
        '-t', '3', '-f', 'framemd5', 'pipe:1',
    ], timeout=20, capture_output=True).stdout
    hashes = {line.rsplit(b',', 1)[-1].strip() for line in frames.splitlines() if not line.startswith(b'#')}
    return len(hashes) >= 3


def render(portrait, audio, output, *, verify_install=False):
    root = runtime_dir()
    if not (_installed(root) if verify_install else ready()):
        raise PortraitRuntimeError('本机数字人推理环境尚未完成安装和验证')
    seconds = _narration_seconds(audio)
    with TemporaryDirectory(prefix='acq-presenter-', dir='/tmp') as temp:
        work = Path(temp)
        photo, locked = work / 'portrait.png', work / 'narration.wav'
        _make_portrait(portrait, photo)
        shutil.copyfile(audio, locked)
        result = _infer(root, work, photo, locked, verify_install)
        if not result.is_file() or not 0 < result.stat().st_size <= MAX_SEGMENT_BYTES:
            raise PortraitRuntimeError('数字人人物片段缺失或超出大小限制')
        if abs(_video_seconds(result) - seconds) > 0.09:
            raise PortraitRuntimeError('数字人人物片段与配音时长不匹配')
        if verify_install and not _video_has_motion(result):
            raise PortraitRuntimeError('本机数字人试片未生成动态人物，请检查模型或换用标准测试肖像')
        # Rendered frames round to 25 fps. Keep the complete locked audio and
        # pad at most two final frames; do not hide truncated inference.
        locked_video = work / 'locked.mp4'
        _run([
            'ffmpeg', '-y', '-nostdin', '-v', 'error',
            '-protocol_whitelist', 'file', '-format_whitelist', 'mov', '-i', str(result),
            '-protocol_whitelist', 'file', '-format_whitelist', 'wav', '-i', str(locked),
            '-map', '0:v:0', '-map', '1:a:0', '-vf', 'tpad=stop_mode=clone:stop_duration=0.09',
            '-t', f'{seconds:.6f}', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-preset', 'veryfast',
            '-c:a', 'aac', '-movflags', '+faststart', str(locked_video),
        ], timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not 0 < locked_video.stat().st_size <= MAX_SEGMENT_BYTES:
            raise PortraitRuntimeError('数字人人物片段超出大小限制')
        with TemporaryDirectory(prefix='.presenter-', dir=output.parent) as stage:
            staged = Path(stage) / 'video.mp4'
            shutil.copyfile(locked_video, staged)
            staged.replace(output)
    if verify_install:
        (root / '.ready').write_text(ENGINE_REVISION + '\n', encoding='ascii')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--portrait', type=Path, required=True)
    parser.add_argument('--audio', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--verify-install', action='store_true', help='Mark this runtime ready after a real local pilot')
    args = parser.parse_args()
    try:
        render(args.portrait, args.audio, args.output, verify_install=args.verify_install)
    except PortraitRuntimeError as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
