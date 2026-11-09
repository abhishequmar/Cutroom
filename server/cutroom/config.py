"""Paths and settings shared across the server."""

from __future__ import annotations

import os
from pathlib import Path

HOST = "127.0.0.1"
DEFAULT_PORT = 8765

# Vite's dev server, allowed as an origin so `npm run dev` can talk to the API.
DEV_PORT = 5173

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_DIST = REPO_ROOT / "web" / "dist"
# Both can be moved for a separate session (checks, demos) without touching your projects.
RUNTIME_DIR = Path(os.environ.get("CUTROOM_RUNTIME_DIR") or REPO_ROOT / ".runtime")
PROJECTS_DIR = Path(os.environ.get("CUTROOM_PROJECTS_DIR") or REPO_ROOT / "projects")


def port_from_env() -> int:
    raw = os.environ.get("CUTROOM_PORT")
    if not raw:
        return DEFAULT_PORT
    try:
        port = int(raw)
    except ValueError as exc:
        raise SystemExit(f"CUTROOM_PORT must be a number, got {raw!r}") from exc
    if not 1024 <= port <= 65535:
        raise SystemExit(f"CUTROOM_PORT must be between 1024 and 65535, got {port}")
    return port
