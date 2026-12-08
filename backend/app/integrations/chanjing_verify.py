"""Run one authenticated 蝉镜 acceptance job as a local server administrator."""
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import resource
import stat
import sys

from ..env import load_env_file
from .chanjing import ChanjingClient, ChanjingError, ENV_KEYS


ROOT = Path(__file__).resolve().parents[3]


def load_config():
    local = ROOT / '.env.local'
    if os.path.lexists(local):
        info = local.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise ChanjingError('请将项目 .env.local 设置为当前用户拥有的常规文件，权限为 0600')
        load_env_file(local, only=ENV_KEYS)


def verify(destination=None):
    folder = ROOT / '.data' / 'chanjing'
    try:
        load_config()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        report = Path(destination) if destination else folder / f'verify-{timestamp}.jsonl'
        with (folder / 'verify.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ChanjingError('已有蝉镜验收命令在运行，请先核对该任务状态') from None
            fd = os.open(report, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8', buffering=1) as journal:
                def emit(event):
                    journal.write(json.dumps(event, ensure_ascii=False) + '\n')
                    if 'result' not in event:
                        print(json.dumps(event, ensure_ascii=False), flush=True)

                try:
                    before = resource.getrusage(resource.RUSAGE_SELF)
                    with ChanjingClient.from_environ(report=emit) as service:
                        result = service.acceptance()
                    after = resource.getrusage(resource.RUSAGE_SELF)
                    result['client_cpu_seconds'] = round(after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime, 3)
                    result['client_peak_rss_mib'] = round(after.ru_maxrss / (1024**2 if sys.platform == 'darwin' else 1024), 1)
                    emit({'result': result})
                    print(f'蝉镜验收通过，结果和临时媒体链接已保存在 {report}', flush=True)
                    return 0
                except ChanjingError as exc:
                    emit({'error': str(exc), **exc.details})
                    return 1
    except FileExistsError:
        print('验收报告已存在。请先核对既有任务，避免重复提交。', file=sys.stderr)
    except (OSError, ChanjingError) as exc:
        if isinstance(exc, ChanjingError):
            print(json.dumps({'error': str(exc), **exc.details}, ensure_ascii=False), file=sys.stderr)
        else:
            print('蝉镜配置或验收报告无法读取或创建，请检查工作区文件权限。', file=sys.stderr)
    return 1
