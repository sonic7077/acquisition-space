"""Compatibility shim forwarding to backend.app.publish_service."""
from __future__ import annotations

from .publish_service.main import main
from .publish_service.scheduler import run_once

__all__ = ["run_once", "main"]

if __name__ == "__main__":
    main()
