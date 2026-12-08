"""Run the local HTTP server and durable writer worker together."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))
from backend.app.env import load_env_file

load_env_file(ROOT / '.env')
host = os.environ.get('ACQUISITION_HOST', '127.0.0.1').strip() or '127.0.0.1'
port = os.environ.get('ACQUISITION_PORT', '8787').strip() or '8787'
public_url = os.environ.get('ACQUISITION_PUBLIC_URL', '').strip().rstrip('/')
forwarded_allow_ips = os.environ.get('ACQUISITION_FORWARDED_ALLOW_IPS', '127.0.0.1').strip()
display_host = '127.0.0.1' if host in ('0.0.0.0', '::') else host

print(f'\n获客空间工作台：{public_url or f"http://{display_host}:{port}"}（监听 {host}:{port}）', flush=True)
print('默认管理员用户名：admin，密码：admin。模型与API Key统一在系统设置中配置。\n', flush=True)

processes = {}
stopping = False

def stop(*_):
    global stopping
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
    for name, cmd in commands.items():
        processes[name] = subprocess.Popen(cmd)
    
    while not stopping:
        for name, cmd in commands.items():
            process = processes[name]
            if process.poll() is not None:
                print(f"[{name}] exited with code {process.returncode}, restarting in 3s...", flush=True)
                if not stopping:
                    time.sleep(3)
                    processes[name] = subprocess.Popen(cmd)
        time.sleep(1)
finally:
    stop()
    for process in processes.values():
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
