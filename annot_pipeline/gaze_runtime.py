"""Locate a private backend without importing any camera/model dependencies."""

from __future__ import annotations

import sys
from pathlib import Path


def bundled_backend() -> Path | None:
    name = "PigChronoGaze.exe" if sys.platform == "win32" else "PigChronoGaze"
    if getattr(sys, "frozen", False):
        candidates = [Path(sys.executable).parent / "gaze-runtime" / name]
    else:
        root = Path(__file__).resolve().parents[1]
        candidates = [
            root / "build/desktop/dist/PigChrono/gaze-runtime" / name,
            root / "build/gaze/dist/PigChronoGaze" / name,
        ]
    return next((path for path in candidates if path.is_file()), None)


def source_python() -> str:
    if getattr(sys, "frozen", False):
        return ""
    root = Path(__file__).resolve().parents[1]
    python = (
        root / ".venv-gaze" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    )
    return str(python) if python.is_file() else sys.executable
