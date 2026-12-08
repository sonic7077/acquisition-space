"""Zero-dependency .env loader for CLI and service entrypoints."""
from __future__ import annotations

import os
from pathlib import Path


def load_env_file(path: Path, *, only: tuple[str, ...] | None = None) -> None:
    """Populate os.environ from a dotenv-style file without overriding shell vars."""
    for key, value in read_env_file(path, only=only).items():
        os.environ.setdefault(key, value)


def read_env_file(path: Path, *, only: tuple[str, ...] | None = None) -> dict[str, str]:
    values = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key or (only is not None and key not in only):
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values.setdefault(key, val)
    return values
