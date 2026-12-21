"""Global cross-process + cross-thread mutex for local Whisper execution.

Prevents simultaneous WhisperModel loads across:
  - Material transcription (`backend/app/integrations/transcript.py`)
  - Video word-level alignment (`scripts/transcribe.py`, invoked by pixel & lanshu renderers)
  - Voice reference transcription (`backend/app/pixel_media.py`, `backend/app/default_writers.py`)

Eliminates the 600 MB - 1.2 GB concurrent RSS memory spike on 4 GB servers.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import threading
import time

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}
_CTX = threading.local()


class WhisperLockTimeout(TimeoutError):
    """Raised when whisper.lock cannot be acquired within the requested timeout."""


@contextmanager
def whisper_lock_dir(data_dir: str | Path | None):
    """Temporarily bind the default data_dir used by `resolve_whisper_lock_path()` in this thread."""
    prev = getattr(_CTX, 'data_dir', None)
    _CTX.data_dir = Path(data_dir).expanduser().resolve() if data_dir is not None else None
    try:
        yield
    finally:
        _CTX.data_dir = prev


def resolve_whisper_lock_path(data_dir: str | Path | None = None) -> Path:
    """Resolve the shared whisper.lock path consistently across web, worker, and script subprocesses."""
    explicit = os.environ.get('ACQUISITION_WHISPER_LOCK', '').strip()
    if explicit:
        path = Path(explicit).expanduser()
        return path.resolve() if path.is_absolute() else path.resolve()
    if data_dir is not None:
        return Path(data_dir).expanduser().resolve() / 'whisper.lock'
    ctx_dir = getattr(_CTX, 'data_dir', None)
    if ctx_dir is not None:
        return Path(ctx_dir).expanduser().resolve() / 'whisper.lock'
    env_dir = os.environ.get('ACQUISITION_DATA_DIR', '').strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve() / 'whisper.lock'
    root = Path(__file__).resolve().parents[1]
    return (root / '.data' / 'whisper.lock').resolve()


def _thread_lock_for(path: Path) -> threading.Lock:
    key = str(path)
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def acquire_whisper_lock(
    *,
    data_dir: str | Path | None = None,
    lock_path: str | Path | None = None,
    timeout: float | None = None,
    poll_interval: float = 0.1,
    on_wait=None,
):
    """Acquire an exclusive thread + OS file lock (fcntl.flock) on `whisper.lock`."""
    target = Path(lock_path).expanduser().resolve() if lock_path is not None else resolve_whisper_lock_path(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    tlock = _thread_lock_for(target)
    deadline = (time.monotonic() + float(timeout)) if timeout is not None else None
    notified_wait = False

    if not tlock.acquire(blocking=False):
        if on_wait is not None:
            notified_wait = True
            try:
                on_wait()
            except Exception:
                pass
        if deadline is None:
            tlock.acquire()
        else:
            rem = max(0.0, deadline - time.monotonic())
            if not tlock.acquire(timeout=rem):
                raise WhisperLockTimeout(f'Timed out waiting for whisper thread lock: {target}')

    fh = None
    locked_fd = False
    try:
        fh = target.open('a')
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked_fd = True
                break
            except BlockingIOError:
                if not notified_wait and on_wait is not None:
                    notified_wait = True
                    try:
                        on_wait()
                    except Exception:
                        pass
                if deadline is not None and time.monotonic() >= deadline:
                    raise WhisperLockTimeout(f'Timed out waiting for whisper file lock: {target}') from None
                sleep_for = poll_interval
                if deadline is not None:
                    sleep_for = min(poll_interval, max(0.01, deadline - time.monotonic()))
                time.sleep(sleep_for)
        yield target
    finally:
        if fh is not None:
            try:
                if locked_fd:
                    fcntl.flock(fh, fcntl.LOCK_UN)
            finally:
                fh.close()
        tlock.release()
