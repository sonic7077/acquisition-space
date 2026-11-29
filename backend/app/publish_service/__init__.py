"""Standalone three-stage scheduled publishing service package."""
from .scheduler import run_once

__all__ = ["run_once"]
