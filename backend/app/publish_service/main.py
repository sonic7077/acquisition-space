"""Standalone process entry point and health probe for the scheduled publish service."""
from __future__ import annotations

from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import signal
import threading
import time
from typing import Any

from ..db import now
from .scheduler import run_once

logger = logging.getLogger(__name__)


@dataclass
class PublishHealthState:
    started_at: str = field(default_factory=now)
    last_tick_at: str | None = None
    ticks: int = 0
    last_worked: bool = False
    last_error: str | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record_tick(self, *, worked: bool, error: str | None = None) -> None:
        with self._lock:
            self.last_tick_at = now()
            self.ticks += 1
            self.last_worked = worked
            self.last_error = error

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            healthy = self.last_error is None
            return {
                "status": "ok" if healthy else "degraded",
                "service": "acquisition-space-publish",
                "pid": os.getpid(),
                "started_at": self.started_at,
                "last_tick_at": self.last_tick_at,
                "ticks": self.ticks,
                "last_worked": self.last_worked,
                "last_error": self.last_error,
            }


def create_health_server(
    health_state: PublishHealthState,
    host: str = "127.0.0.1",
    port: int = 8011,
) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path not in ("/healthz", "/health"):
                self.send_response(404)
                self.end_headers()
                return
            payload = health_state.snapshot()
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(200 if payload["status"] == "ok" else 503)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    ThreadingHTTPServer.allow_reuse_address = True
    return ThreadingHTTPServer((host, port), Handler)


def main() -> None:
    from ..main import create_app

    app = create_app()
    host = os.environ.get("PUBLISH_SERVICE_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.environ.get("PUBLISH_SERVICE_PORT", "8011"))
    health_state = PublishHealthState()
    health_server: ThreadingHTTPServer | None = None
    if port > 0:
        try:
            health_server = create_health_server(health_state, host=host, port=port)
            thread = threading.Thread(target=health_server.serve_forever, daemon=True)
            thread.start()
        except OSError as exc:
            logger.warning("Publish health server failed to bind %s:%s (%s); scheduler will continue without health probe", host, port, exc)
            health_server = None

    stop_event = threading.Event()

    def _handle_signal(*_: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    try:
        while not stop_event.is_set():
            worked = False
            try:
                worked = run_once(app)
                health_state.record_tick(worked=worked, error=None)
            except Exception as exc:
                logger.exception("Publish scheduler tick failed")
                health_state.record_tick(worked=False, error=f"scheduler_error:{type(exc).__name__}")
            stop_event.wait(2 if worked else 5)
    finally:
        if health_server is not None:
            health_server.shutdown()
            health_server.server_close()


if __name__ == "__main__":
    main()
