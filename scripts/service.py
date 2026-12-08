"""Start the workbench independently of the terminal; serialize double clicks."""
import fcntl
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import urllib.request

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _data_dir(root):
    raw = os.environ.get('ACQUISITION_DATA_DIR', '').strip()
    if not raw:
        return root / '.data'
    path = Path(raw).expanduser()
    return path.resolve() if path.is_absolute() else (root / path).resolve()


def _probe_host(host=None):
    raw = (host if host is not None else os.environ.get('ACQUISITION_HOST', '127.0.0.1')).strip()
    if not raw or raw in ('0.0.0.0', '::'):
        return '127.0.0.1'
    return raw


def healthy(port, host=None):
    target = _probe_host(host)
    try:
        with _NO_PROXY_OPENER.open(f'http://{target}:{port}/api/health', timeout=1) as response:
            data = json.load(response)
            return data.get('status') == 'ok' and data.get('version') == '0.1.0'
    except (OSError, ValueError):
        return False


def start(root, python, port=8787, host=None):
    root = Path(root).resolve()
    data = _data_dir(root)
    data.mkdir(parents=True, exist_ok=True)
    bind_host = (host if host is not None else os.environ.get('ACQUISITION_HOST', '127.0.0.1')).strip() or '127.0.0.1'
    probe_host = _probe_host(bind_host)
    with (data / f'service-{port}.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pidfile = data / f'service-{port}.pid'
        if healthy(port, probe_host):
            return int(pidfile.read_text()) if pidfile.exists() else 0
        with socket.socket() as probe:
            probe.settimeout(.5)
            # Binding a recently stopped port misclassifies TCP TIME_WAIT as a listener.
            if probe.connect_ex((probe_host, port)) == 0:
                raise RuntimeError(f'端口{port}已占用且健康检查失败，请查看 {data / "server.log"}')
        env = {**os.environ, 'ACQUISITION_HOST': bind_host, 'ACQUISITION_PORT': str(port), 'PYTHONUNBUFFERED': '1'}
        with (data / 'server.log').open('ab') as log:
            process = subprocess.Popen(
                [python, str(root / 'scripts/run.py')],
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
        pidfile.write_text(str(process.pid))
        for _ in range(100):
            if process.poll() is not None:
                pidfile.unlink(missing_ok=True)
                raise RuntimeError(f'服务启动失败，请查看 {data / "server.log"}')
            if healthy(port, probe_host):
                return process.pid
            time.sleep(.1)
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except OSError:
            process.terminate()
        pidfile.unlink(missing_ok=True)
        raise RuntimeError(f'服务启动超时，请查看 {data / "server.log"}')


if __name__ == '__main__':
    root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(root))
    from backend.app.env import load_env_file
    load_env_file(root / '.env')
    host = os.environ.get('ACQUISITION_HOST', '127.0.0.1').strip() or '127.0.0.1'
    port = int(os.environ.get('ACQUISITION_PORT', '8787'))
    public_url = os.environ.get('ACQUISITION_PUBLIC_URL', '').strip().rstrip('/')
    display_url = public_url or f'http://{_probe_host(host)}:{port}'
    log_path = _data_dir(root) / 'server.log'
    try:
        pid = start(root, sys.executable, port, host=host)
        print(f'获客空间已启动：{display_url}（监听 {host}:{port}，进程 {pid or "已运行"}）\n关闭此窗口不会停止服务。日志：{log_path}')
    except RuntimeError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
