"""Install and verify the on-device SadTalker runtime for 获客空间."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import fcntl
from hashlib import file_digest
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


ENGINE_REPO = 'https://github.com/OpenTalker/SadTalker.git'
ENGINE_REVISION = 'cd4c0465ae0b54a6f85af57f5c65fec9fe23e7f8'
SADTALKER_RELEASE = 'https://github.com/OpenTalker/SadTalker/releases/download/v0.0.2-rc'
FACEXLIB_RELEASE = 'https://github.com/xinntao/facexlib/releases/download/v0.1.0'
RANGE_BYTES = 25 * 1024 * 1024


@dataclass(frozen=True)
class ModelAsset:
    path: str
    url: str
    size: int
    digest: str


ASSETS = (
    ModelAsset('checkpoints/SadTalker_V0.0.2_256.safetensors', f'{SADTALKER_RELEASE}/SadTalker_V0.0.2_256.safetensors',
               725_066_984, 'c211f5d6de003516bf1bbda9f47049a4c9c99133b1ab565c6961e5af16477bff'),
    ModelAsset('checkpoints/mapping_00109-model.pth.tar', f'{SADTALKER_RELEASE}/mapping_00109-model.pth.tar',
               155_779_231, '84a8642468a3fcfdd9ab6be955267043116c2bec2284686a5262f1eaf017f64c'),
    ModelAsset('weights/alignment_WFLW_4HG.pth', f'{FACEXLIB_RELEASE}/alignment_WFLW_4HG.pth',
               193_670_248, 'bbfd137307a4c7debd5c283b9b0ce539466cee417ac0a155e184d857f9f2899c'),
    ModelAsset('weights/detection_Resnet50_Final.pth', f'{FACEXLIB_RELEASE}/detection_Resnet50_Final.pth',
               109_497_761, '6d1de9c2944f2ccddca5f5e010ea5ae64a39845a86311af6fdf30841b0a5a16d'),
)


def _matches(path, asset):
    if not path.is_file() or path.stat().st_size != asset.size:
        return False
    with path.open('rb') as source:
        return file_digest(source, 'sha256').hexdigest() == asset.digest


def _fetch_range(url, start, end, total, output):
    headers = output.with_suffix('.headers')
    output.unlink(missing_ok=True)
    headers.unlink(missing_ok=True)
    try:
        subprocess.run([
            'curl', '-fsSL', '--proto', '=https', '--proto-redir', '=https', '--connect-timeout', '8',
            '--max-time', '110', '--speed-time', '22', '--speed-limit', '4000', '-r', f'{start}-{end}',
            '-D', str(headers), '-o', str(output), f'{url}?chunk={start}-{end}',
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not headers.is_file() or not output.is_file():
            return False
        ranges = re.findall(r'^Content-Range: bytes (\d+)-(\d+)/(\d+)\s*$', headers.read_bytes().decode('iso-8859-1'), re.I | re.M)
        expected = (str(start), str(end), str(total))
        return bool(ranges and ranges[-1] == expected and 0 < output.stat().st_size <= end - start + 1)
    finally:
        headers.unlink(missing_ok=True)


def _download_part(asset, pool, start):
    end = min(start + RANGE_BYTES, asset.size) - 1
    size = end - start + 1
    part = pool / f'{Path(asset.path).name}.{start:09d}'
    partial = part.with_suffix(f'{part.suffix}.tmp')
    incoming = part.with_suffix(f'{part.suffix}.incoming')
    if part.is_file() and part.stat().st_size == size:
        return part
    for _attempt in range(8):
        offset = partial.stat().st_size if partial.is_file() else 0
        if offset == size:
            partial.replace(part)
            return part
        if offset > size:
            partial.unlink()
            continue
        if _fetch_range(asset.url, start + offset, end, asset.size, incoming):
            with incoming.open('rb') as source, partial.open('ab') as destination:
                shutil.copyfileobj(source, destination)
        incoming.unlink(missing_ok=True)
    if partial.is_file() and partial.stat().st_size == size:
        partial.replace(part)
        return part
    raise RuntimeError(f'{Path(asset.path).name} 下载中断，重新执行可续传')


def download_asset(root, asset):
    target = root / asset.path
    if _matches(target, asset):
        return
    target.parent.mkdir(exist_ok=True, parents=True)
    parts = root / 'downloads'
    parts.mkdir(exist_ok=True)
    print(f'下载 {target.name}（{asset.size // (1024 ** 2)} MiB）', flush=True)
    with ThreadPoolExecutor(max_workers=10) as workers:
        futures = [workers.submit(_download_part, asset, parts, start) for start in range(0, asset.size, RANGE_BYTES)]
        chunks = [future.result() for future in futures]
    with TemporaryDirectory(dir=target.parent) as stage:
        complete = Path(stage) / target.name
        with complete.open('wb') as output:
            for chunk in chunks:
                with chunk.open('rb') as source:
                    shutil.copyfileobj(source, output)
        if not _matches(complete, asset):
            for chunk in chunks:
                chunk.unlink()
            raise RuntimeError(f'{target.name} 未通过 SHA-256 校验，请重新下载')
        complete.replace(target)
    for chunk in chunks:
        chunk.unlink()


def _install_source(root):
    source = root / 'SadTalker'
    if not source.exists():
        with TemporaryDirectory(dir=root) as stage:
            checkout = Path(stage) / 'SadTalker'
            subprocess.run(['git', 'init', '--quiet', str(checkout)], check=True)
            subprocess.run(['git', 'remote', 'add', 'origin', ENGINE_REPO], check=True, cwd=checkout)
            subprocess.run(['git', 'fetch', '--depth', '1', 'origin', ENGINE_REVISION], check=True, cwd=checkout)
            subprocess.run(['git', 'checkout', '--quiet', '--detach', ENGINE_REVISION], check=True, cwd=checkout)
            checkout.replace(source)
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=source, text=True).strip()
    changes = subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=no'], cwd=source, text=True)
    if revision != ENGINE_REVISION or changes:
        raise RuntimeError(f'本机 SadTalker 源码与固定版本不一致，请检查 {source}')
    return source


def _install_dependencies(root):
    environment = root / 'venv'
    python = environment / 'bin/python'
    if not python.is_file():
        python_version = '3.11.12-macos-aarch64-none' if sys.platform == 'darwin' else '3.11.12'
        subprocess.run(['uv', 'venv', '--managed-python', '--python', python_version, str(environment)], check=True)
    pip = ['uv', 'pip', 'install', '--python', str(python)]
    subprocess.run([*pip, 'numpy==1.23.5', 'setuptools==69.5.1', 'wheel==0.43.0', 'Cython==3.0.12'], check=True)
    torch = ['torch==2.1.2', 'torchvision==0.16.2']
    if sys.platform == 'linux':
        subprocess.run([*pip, '--index-url', 'https://download.pytorch.org/whl/cpu', *torch], check=True)
        # Keep the CPU build during the remaining PyPI install.
        torch = [package + '+cpu' for package in torch]
    subprocess.run([
        *pip, '--no-build-isolation-package', 'basicsr', *torch,
        'numpy==1.23.5', 'face_alignment==1.3.5', 'imageio==2.37.0', 'imageio-ffmpeg==0.4.9',
        'librosa==0.9.2', 'numba==0.59.1', 'resampy==0.3.1', 'pydub==0.25.1', 'scipy==1.10.1',
        'kornia==0.6.8', 'tqdm==4.67.1', 'yacs==0.1.8', 'pyyaml==6.0.2', 'joblib==1.1.0',
        'scikit-image==0.20.0', 'basicsr==1.4.2', 'facexlib==0.3.0', 'gfpgan==1.3.8', 'av==12.3.0',
        'safetensors==0.4.5', 'opencv-python==4.8.1.78', 'pillow==9.5.0',
    ], check=True)
    return python


def setup():
    # Intel Python can run under Rosetta on Apple Silicon. Trust the host's
    # architecture and create a native runtime even with a translated caller.
    machine = platform.machine()
    if sys.platform == 'darwin' and machine != 'arm64':
        result = subprocess.run(['/usr/sbin/sysctl', '-n', 'hw.optional.arm64'], capture_output=True, text=True)
        if result.stdout.strip() == '1':
            machine = 'arm64'
    if (sys.platform, machine) not in {('darwin', 'arm64'), ('linux', 'x86_64')}:
        raise RuntimeError('本安装脚本适用于 Apple Silicon macOS 或 x86_64 Linux')
    missing = [name for name in ('git', 'uv', 'curl', 'ffmpeg', 'ffprobe') if not shutil.which(name)]
    if missing:
        raise RuntimeError(f'请先安装 {", ".join(missing)}')
    root = Path.home() / '.local/share/acquisition-space/lanshu-presenter'
    root.mkdir(mode=0o700, exist_ok=True, parents=True)
    with (root / '.install.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('已有本机数字人安装进程在运行') from error
        (root / '.ready').unlink(missing_ok=True)
        source = _install_source(root)
        python = _install_dependencies(root)
        for asset in ASSETS:
            download_asset(root, asset)
        _verify(root, source, python)


def _verify(root, source, python):
    with TemporaryDirectory(dir=root) as temporary:
        demo = Path(temporary)
        narration = demo / 'narration.wav'
        subprocess.run([
            'ffmpeg', '-nostdin', '-v', 'error', '-ss', '0.65', '-i', str(source / 'examples/driven_audio/bus_chinese.wav'),
            '-t', '0.36', '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', str(narration),
        ], check=True)
        subprocess.run([
            str(python), str(Path(__file__).with_name('lanshu_portrait_runtime.py')), '--verify-install',
            '--portrait', str(source / 'examples/source_image/art_2.png'), '--audio', str(narration),
            '--output', str(demo / 'presenter.mp4'),
        ], check=True)
    print('本机数字人模型和示例口播已验证')


if __name__ == '__main__':
    os.umask(0o077)
    try:
        setup()
    except (RuntimeError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(f'安装本机数字人失败：{error}') from None
