"""Lightweight in-process HTTP telemetry and Linux host resource metrics.

Designed for admin-only observability (`GET /api/system/metrics`) during
automated load/stress testing and live health diagnostics. Uses only Python
standard library + Linux `/proc` files with clean fallbacks on macOS.
"""
from collections import deque
from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import re
import resource
import shutil
import socket
import sys
import threading
import time

_IGNORED_METRICS_PATHS = {'/api/system/metrics', '/internal/agents/poll'}
_HEX_OR_UUID_RE = re.compile(r'^[0-9a-fA-F-]{8,}$')
_NUM_SEG_RE = re.compile(r'^\d+$')
_SECRET_HINT_RE = re.compile(r'(?i)(bearer\s+\S+|token[=:]\s*\S+|password[=:]\s*\S+|secret[=:]\s*\S+|api[_-]?key[=:]\s*\S+)')


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_path(path: str) -> str:
    raw = (path or '/').split('?', 1)[0]
    parts = []
    for seg in raw.split('/'):
        if not seg:
            continue
        if _NUM_SEG_RE.match(seg) or (len(seg) >= 16 and _HEX_OR_UUID_RE.match(seg)):
            parts.append('{id}')
        else:
            parts.append(seg)
    return '/' + '/'.join(parts)


def _sanitize_error_message(message: str) -> str:
    cleaned = _SECRET_HINT_RE.sub('[REDACTED]', str(message or ''))
    cleaned = ' '.join(cleaned.split())
    return cleaned[:240]


def _read_linux_proc_stat() -> tuple[int, int, int] | None:
    """Return (total_jiffies, idle_jiffies, iowait_jiffies) from /proc/stat."""
    try:
        with open('/proc/stat', 'r', encoding='utf-8') as f:
            line = f.readline()
    except OSError:
        return None
    if not line.startswith('cpu '):
        return None
    fields = [int(x) for x in line.split()[1:] if x.isdigit()]
    if len(fields) < 4:
        return None
    idle = fields[3]
    iowait = fields[4] if len(fields) > 4 else 0
    total = sum(fields)
    return total, idle + iowait, iowait


def _read_linux_meminfo() -> dict:
    info: dict[str, int] = {}
    try:
        with open('/proc/meminfo', 'r', encoding='utf-8') as f:
            for line in f:
                if ':' not in line:
                    continue
                key, rest = line.split(':', 1)
                tokens = rest.strip().split()
                if tokens and tokens[0].isdigit():
                    info[key.strip()] = int(tokens[0])  # KiB
    except OSError:
        return {
            'supported': False,
            'total_mb': None,
            'used_mb': None,
            'available_mb': None,
            'used_pct': None,
            'swap_total_mb': None,
            'swap_used_mb': None,
        }
    total_kb = info.get('MemTotal', 0)
    avail_kb = info.get(
        'MemAvailable',
        info.get('MemFree', 0) + info.get('Buffers', 0) + info.get('Cached', 0),
    )
    used_kb = max(0, total_kb - avail_kb)
    swap_total_kb = info.get('SwapTotal', 0)
    swap_free_kb = info.get('SwapFree', 0)
    swap_used_kb = max(0, swap_total_kb - swap_free_kb)
    used_pct = round((used_kb / total_kb) * 100.0, 2) if total_kb > 0 else None
    return {
        'supported': total_kb > 0,
        'total_mb': round(total_kb / 1024.0, 2),
        'used_mb': round(used_kb / 1024.0, 2),
        'available_mb': round(avail_kb / 1024.0, 2),
        'used_pct': used_pct,
        'swap_total_mb': round(swap_total_kb / 1024.0, 2),
        'swap_used_mb': round(swap_used_kb / 1024.0, 2),
    }


def _read_process_memory_and_fds() -> dict:
    rss_mb = None
    hwm_mb = None
    os_threads = None
    open_fds = None

    try:
        with open('/proc/self/status', 'r', encoding='utf-8') as f:
            for line in f:
                if line.startswith('VmRSS:'):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        rss_mb = round(int(parts[1]) / 1024.0, 2)
                elif line.startswith('VmHWM:'):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        hwm_mb = round(int(parts[1]) / 1024.0, 2)
                elif line.startswith('Threads:'):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        os_threads = int(parts[1])
    except OSError:
        pass

    if rss_mb is None:
        try:
            max_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            # macOS reports ru_maxrss in bytes; Linux reports KiB.
            divisor = 1048576.0 if sys.platform == 'darwin' else 1024.0
            hwm_mb = round(max_rss / divisor, 2)
            rss_mb = hwm_mb
        except Exception:
            pass

    for fd_dir in ('/proc/self/fd', '/dev/fd'):
        try:
            open_fds = len(os.listdir(fd_dir))
            break
        except OSError:
            continue

    fd_soft_limit = None
    try:
        fd_soft_limit = int(resource.getrlimit(resource.RLIMIT_NOFILE)[0])
    except Exception:
        pass

    return {
        'rss_mb': rss_mb,
        'hwm_mb': hwm_mb,
        'os_threads': os_threads,
        'python_threads': threading.active_count(),
        'open_fds': open_fds,
        'fd_soft_limit': fd_soft_limit,
    }


def _read_load_avg() -> tuple[float | None, float | None, float | None]:
    try:
        l1, l5, l15 = os.getloadavg()
        return round(l1, 2), round(l5, 2), round(l15, 2)
    except (OSError, AttributeError):
        return None, None, None


def _read_host_uptime_sec() -> float | None:
    try:
        with open('/proc/uptime', 'r', encoding='utf-8') as f:
            first = f.read().strip().split()[0]
            return round(float(first), 1)
    except (OSError, ValueError, IndexError):
        return None


def _read_disk_and_db(data_dir: Path, db_pool_name: str) -> tuple[dict, dict]:
    disk = {
        'total_gb': None,
        'used_gb': None,
        'free_gb': None,
        'used_pct': None,
    }
    try:
        usage = shutil.disk_usage(data_dir)
        gb = 1024.0 ** 3
        disk = {
            'total_gb': round(usage.total / gb, 2),
            'used_gb': round(usage.used / gb, 2),
            'free_gb': round(usage.free / gb, 2),
            'used_pct': round((usage.used / usage.total) * 100.0, 2) if usage.total > 0 else None,
        }
    except OSError:
        pass

    def _file_mb(name: str) -> float:
        p = data_dir / name
        try:
            return round(p.stat().st_size / 1048576.0, 3) if p.exists() else 0.0
        except OSError:
            return 0.0

    db_info = {
        'pool': db_pool_name,
        'db_size_mb': _file_mb('system.db'),
        'wal_size_mb': _file_mb('system.db-wal'),
        'shm_size_mb': _file_mb('system.db-shm'),
    }
    return disk, db_info


class MetricsTracker:
    """Thread-safe HTTP request, latency, error, and CPU interval tracker."""

    def __init__(self, max_errors: int = 50):
        self.pid = os.getpid()
        self.hostname = socket.gethostname()
        self.started_at = _utc_now_iso()
        self.started_mono = time.monotonic()

        self._http_lock = threading.Lock()
        self._in_flight = 0
        self._peak_in_flight = 0
        self._total_requests = 0
        self._status_counts = {'2xx': 0, '3xx': 0, '4xx': 0, '5xx': 0}
        self._unhandled_exceptions = 0

        self._window_started_at = self.started_at
        self._window_peak_in_flight = 0
        self._window_requests = 0
        self._window_status_counts = {'2xx': 0, '3xx': 0, '4xx': 0, '5xx': 0}
        self._window_unhandled_exceptions = 0
        self._window_latency_sum_ms = 0.0
        self._window_max_latency_ms = 0.0
        self._window_paths: dict[str, dict] = {}
        self._recent_errors: deque[dict] = deque(maxlen=max_errors)

        self._cpu_lock = threading.Lock()
        self._last_host_stat = _read_linux_proc_stat()
        self._last_host_sample_mono = time.monotonic()
        self._last_host_cpu_pct: float | None = None
        self._last_host_iowait_pct: float | None = None

        ru = resource.getrusage(resource.RUSAGE_SELF)
        self._last_proc_cpu_sec = float(ru.ru_utime + ru.ru_stime)
        self._last_proc_sample_mono = time.monotonic()
        self._last_proc_cpu_single_pct: float = 0.0
        self._last_proc_cpu_total_pct: float = 0.0

    def begin_request(self, path: str) -> tuple[float, bool]:
        if path in _IGNORED_METRICS_PATHS:
            return time.monotonic(), False
        with self._http_lock:
            self._in_flight += 1
            if self._in_flight > self._peak_in_flight:
                self._peak_in_flight = self._in_flight
            if self._in_flight > self._window_peak_in_flight:
                self._window_peak_in_flight = self._in_flight
        return time.monotonic(), True

    def cancel_request(self, token: tuple[float, bool]) -> None:
        _, counted = token
        if not counted:
            return
        with self._http_lock:
            self._in_flight = max(0, self._in_flight - 1)

    def end_request(
        self,
        token: tuple[float, bool],
        method: str,
        path: str,
        status_code: int,
        *,
        error_type: str | None = None,
        error_message: str | None = None,
        unhandled: bool = False,
    ) -> None:
        start_mono, counted = token
        if not counted:
            return
        latency_ms = round(max(0.0, (time.monotonic() - start_mono) * 1000.0), 2)
        bucket = (
            '2xx' if 200 <= status_code < 300 else
            '3xx' if 300 <= status_code < 400 else
            '4xx' if 400 <= status_code < 500 else
            '5xx'
        )
        norm_path = _normalize_path(path)
        with self._http_lock:
            self._in_flight = max(0, self._in_flight - 1)
            self._total_requests += 1
            self._status_counts[bucket] += 1

            self._window_requests += 1
            self._window_status_counts[bucket] += 1
            self._window_latency_sum_ms += latency_ms
            if latency_ms > self._window_max_latency_ms:
                self._window_max_latency_ms = latency_ms

            if unhandled:
                self._unhandled_exceptions += 1
                self._window_unhandled_exceptions += 1

            if len(self._window_paths) < 120 or norm_path in self._window_paths:
                stat = self._window_paths.get(norm_path)
                if stat is None:
                    stat = {'count': 0, 'errors_5xx': 0, 'sum_ms': 0.0, 'max_ms': 0.0}
                    self._window_paths[norm_path] = stat
                stat['count'] += 1
                if bucket == '5xx':
                    stat['errors_5xx'] += 1
                stat['sum_ms'] += latency_ms
                if latency_ms > stat['max_ms']:
                    stat['max_ms'] = latency_ms

            if unhandled or status_code >= 500:
                self._recent_errors.append({
                    'timestamp': _utc_now_iso(),
                    'method': (method or 'GET').upper(),
                    'path': norm_path,
                    'status_code': int(status_code),
                    'latency_ms': latency_ms,
                    'unhandled': bool(unhandled),
                    'error_type': error_type or f'HTTP{status_code}',
                    'error_message': _sanitize_error_message(error_message or f'HTTP {status_code}'),
                })

    def _sample_cpu(self) -> tuple[float | None, float | None, float, float]:
        cores = max(1, os.cpu_count() or 1)
        with self._cpu_lock:
            now_mono = time.monotonic()

            # Host CPU from /proc/stat
            cur_host = _read_linux_proc_stat()
            if cur_host is not None and self._last_host_stat is not None:
                if (now_mono - self._last_host_sample_mono) >= 0.05:
                    dt = cur_host[0] - self._last_host_stat[0]
                    di = cur_host[1] - self._last_host_stat[1]
                    dw = cur_host[2] - self._last_host_stat[2]
                    if dt > 0:
                        used_pct = max(0.0, min(100.0, ((dt - di) / dt) * 100.0))
                        iowait_pct = max(0.0, min(100.0, (dw / dt) * 100.0))
                        self._last_host_cpu_pct = round(used_pct, 2)
                        self._last_host_iowait_pct = round(iowait_pct, 2)
                    self._last_host_stat = cur_host
                    self._last_host_sample_mono = now_mono
            elif cur_host is not None:
                self._last_host_stat = cur_host
                self._last_host_sample_mono = now_mono

            # Process CPU from rusage
            ru = resource.getrusage(resource.RUSAGE_SELF)
            cur_proc = float(ru.ru_utime + ru.ru_stime)
            wall_delta = now_mono - self._last_proc_sample_mono
            if wall_delta >= 0.05:
                cpu_delta = max(0.0, cur_proc - self._last_proc_cpu_sec)
                single_pct = (cpu_delta / wall_delta) * 100.0
                total_pct = single_pct / cores
                self._last_proc_cpu_single_pct = round(single_pct, 2)
                self._last_proc_cpu_total_pct = round(total_pct, 2)
                self._last_proc_cpu_sec = cur_proc
                self._last_proc_sample_mono = now_mono

            return (
                self._last_host_cpu_pct,
                self._last_host_iowait_pct,
                self._last_proc_cpu_single_pct,
                self._last_proc_cpu_total_pct,
            )

    def snapshot(
        self,
        data_dir: Path,
        *,
        db_pool_name: str = 'unknown',
        reset_window: bool = False,
    ) -> dict:
        host_cpu_pct, host_iowait_pct, proc_cpu_single, proc_cpu_total = self._sample_cpu()
        mem = _read_linux_meminfo()
        proc_mem = _read_process_memory_and_fds()
        l1, l5, l15 = _read_load_avg()
        host_uptime_sec = _read_host_uptime_sec()
        disk, db_info = _read_disk_and_db(Path(data_dir), db_pool_name)
        cores = max(1, os.cpu_count() or 1)

        with self._http_lock:
            if reset_window:
                self._window_started_at = _utc_now_iso()
                self._window_peak_in_flight = self._in_flight
                self._window_requests = 0
                self._window_status_counts = {'2xx': 0, '3xx': 0, '4xx': 0, '5xx': 0}
                self._window_unhandled_exceptions = 0
                self._window_latency_sum_ms = 0.0
                self._window_max_latency_ms = 0.0
                self._window_paths = {}

            win_req = self._window_requests
            win_avg_ms = round(self._window_latency_sum_ms / win_req, 2) if win_req > 0 else 0.0
            top_slow = sorted(
                (
                    {
                        'path': p,
                        'count': s['count'],
                        'errors_5xx': s['errors_5xx'],
                        'avg_ms': round(s['sum_ms'] / s['count'], 2) if s['count'] else 0.0,
                        'max_ms': round(s['max_ms'], 2),
                    }
                    for p, s in self._window_paths.items()
                ),
                key=lambda item: item['avg_ms'],
                reverse=True,
            )[:12]
            http_data = {
                'in_flight': self._in_flight,
                'peak_in_flight': self._peak_in_flight,
                'total_requests': self._total_requests,
                'status_counts': dict(self._status_counts),
                'unhandled_exceptions': self._unhandled_exceptions,
                'window_reset': bool(reset_window),
                'window_started_at': self._window_started_at,
                'window_requests': win_req,
                'window_peak_in_flight': self._window_peak_in_flight,
                'window_status_counts': dict(self._window_status_counts),
                'window_unhandled_exceptions': self._window_unhandled_exceptions,
                'window_avg_latency_ms': win_avg_ms,
                'window_max_latency_ms': round(self._window_max_latency_ms, 2),
                'top_slow_paths': top_slow,
            }
            recent_errors = list(self._recent_errors)

        return {
            'timestamp': _utc_now_iso(),
            'hostname': self.hostname,
            'platform': sys.platform,
            'os_release': platform.release(),
            'host_uptime_sec': host_uptime_sec,
            'process': {
                'pid': self.pid,
                'started_at': self.started_at,
                'uptime_sec': round(time.monotonic() - self.started_mono, 1),
                'cpu_pct_single_core': proc_cpu_single,
                'cpu_pct_total_capacity': proc_cpu_total,
                **proc_mem,
            },
            'cpu': {
                'cores': cores,
                'host_used_pct': host_cpu_pct,
                'host_iowait_pct': host_iowait_pct,
                'load_1m': l1,
                'load_5m': l5,
                'load_15m': l15,
            },
            'memory': mem,
            'disk': disk,
            'database': db_info,
            'http': http_data,
            'recent_errors': recent_errors,
        }
