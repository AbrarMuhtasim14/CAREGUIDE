"""Vercel serverless entrypoint for the Meridian P2P Compliance FastAPI backend."""

from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent
SRC_DIR = BACKEND_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

if os.environ.get("VERCEL"):
    os.environ.setdefault("HOME", "/tmp")
    os.environ.setdefault("XDG_DATA_HOME", "/tmp/.local/share")
    os.environ.setdefault("XDG_CONFIG_HOME", "/tmp/.config")
    os.environ.setdefault("XDG_CACHE_HOME", "/tmp/.cache")
    os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
    os.environ.setdefault("OTEL_SDK_DISABLED", "true")

from p2p_flow.api.main import app  # noqa: E402

__all__ = ["app"]
