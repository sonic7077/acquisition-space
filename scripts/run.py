"""Run the local HTTP server and durable writer worker together."""
import fcntl
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from backend.app.env import load_env_file

LOG_MAX_BYTES = 20 * 1024 * 1024
LOG_BACKUP_COUNT = 5


def _resolve_data_dir(root: Path) -> Path:
    raw = os.environ.get('ACQUISITION_DATA_DIR', '').strip()
    if not raw:
        return root / '.data'
    p = Path(raw).expanduser()
    return p.resolve() if p.is_absolute() else (root / p).resolve()


def rotate_log_copytruncate(log_path: Path, max_bytes: int = LOG_MAX_BYTES, backups: int = LOG_BACKUP_COUNT) -> bool:
    """Rotate an O_APPEND server.log safely in-place without invalidating child stdout/stderr file descriptors."""
    try:
        if not log_path.is_file() or log_path.stat().st_size <= max_bytes:
            return False
        for idx in range(backups - 1, 0, -1):
            src = log_path.with_name(f'{log_path.name}.{idx}')
            dst = log_path.with_name(f'{log_path.name}.{idx + 1}')
            if src.exists():
                src.replace(dst)
        backup_1 = log_path.with_name(f'{log_path.name}.1')
        size = log_path.stat().st_size
        with log_path.open('rb') as reader, backup_1.open('wb') as writer:
            if size > max_bytes:
                reader.seek(size - max_bytes)
            shutil.copyfileobj(reader, writer, length=1024 * 1024)
        os.truncate(log_path, 0)
        return True
    except OSError:
        return False


def main() -> None:
    os.chdir(ROOT)
    load_env_file(ROOT / '.env')
    host = os.environ.get('ACQUISITION_HOST', '127.0.0.1').strip() or '127.0.0.1'
    port = os.environ.get('ACQUISITION_PORT', '8787').strip() or '8787'
    public_url = os.environ.get('ACQUISITION_PUBLIC_URL', '').strip().rstrip('/')
    forwarded_allow_ips = os.environ.get('ACQUISITION_FORWARDED_ALLOW_IPS', '127.0.0.1').strip()
    display_host = '127.0.0.1' if host in ('0.0.0.0', '::') else host

    data_dir = _resolve_data_dir(ROOT)
    data_dir.mkdir(parents=True, exist_ok=True)
    singleton_lock_path = data_dir / f'run-{port}.lock'
    singleton_lock_handle = singleton_lock_path.open('a')
    try:
        fcntl.flock(singleton_lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f'[run.py] 端口 {port} 已有守护进程持有单例锁 ({singleton_lock_path})，本次重复启动自动退出。', flush=True)
        sys.exit(0)
    singleton_lock_handle.seek(0)
    singleton_lock_handle.truncate()
    singleton_lock_handle.write(f'{os.getpid()}\n')
    singleton_lock_handle.flush()

    server_log_path = data_dir / 'server.log'
    rotate_log_copytruncate(server_log_path)

    print(f'\n获客空间工作台：{public_url or f"http://{display_host}:{port}"}（监听 {host}:{port}）', flush=True)
    print('默认管理员用户名：admin，密码：admin。模型与API Key统一在系统设置中配置。\n', flush=True)

    processes: dict[str, subprocess.Popen] = {}
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True
        for process in processes.values():
            if process.poll() is None:
                process.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    uvicorn_cmd = [
        sys.executable, '-m', 'uvicorn', 'backend.app.main:create_app',
        '--factory', '--host', host, '--port', port,
    ]
    if forwarded_allow_ips:
        uvicorn_cmd.extend(['--proxy-headers', '--forwarded-allow-ips', forwarded_allow_ips])

    commands = {
        'worker': [sys.executable, '-m', 'backend.app.worker'],
        'uvicorn': uvicorn_cmd,
    }

    enable_in_process_publish = os.environ.get('ENABLE_IN_PROCESS_PUBLISH_WORKER', 'true').strip().lower() not in ('0', 'false', 'no')
    if enable_in_process_publish:
        commands['publish'] = [sys.executable, '-m', 'backend.app.publish_service.main']

    try:
        started_at = {}
        rapid_failures = {}
        for name, cmd in commands.items():
            processes[name] = subprocess.Popen(cmd)
            started_at[name] = time.monotonic()
            rapid_failures[name] = 0

        last_log_check = time.monotonic()
        while not stopping:
            now_mono = time.monotonic()
            if now_mono - last_log_check >= 60:
                last_log_check = now_mono
                rotate_log_copytruncate(server_log_path)
            for name, cmd in commands.items():
                process = processes[name]
                if process.poll() is not None:
                    uptime = now_mono - started_at.get(name, now_mono)
                    rapid_failures[name] = (rapid_failures.get(name, 0) + 1) if uptime < 10 else 0
                    delay = min(30, 3 * (2 ** min(rapid_failures[name], 3)))
                    print(f"[{name}] exited with code {process.returncode}, restarting in {delay}s...", flush=True)
                    if not stopping:
                        time.sleep(delay)
                        if not stopping:
                            processes[name] = subprocess.Popen(cmd)
                            started_at[name] = time.monotonic()
            time.sleep(1)
    finally:
        stop()
        for process in processes.values():
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()


if __name__ == '__main__':
    main()
