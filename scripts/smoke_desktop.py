#!/usr/bin/env python3
"""Verify a built/installed app with synthetic frames and an isolated user config."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import tomllib
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.create_demo import create_demo


@contextmanager
def data_drive(root: Path, program: Path):
    """Keep test data on a different Windows drive from the installed app."""
    if sys.platform != "win32" or root.drive.lower() != program.drive.lower():
        yield root
        return
    import ctypes

    used = ctypes.windll.kernel32.GetLogicalDrives()
    for letter in reversed("DEFGHIJKLMNOPQRSTUVWXYZ"):
        if used & (1 << (ord(letter) - ord("A"))):
            continue
        drive = letter + ":"
        subprocess.run(["subst", drive, str(root)], check=True)
        try:
            yield Path(drive + "/")
        finally:
            subprocess.run(["subst", drive, "/D"], check=True)
        return
    raise RuntimeError("No unused drive letter for the Windows install test")


def smoke_desktop(program: Path) -> dict:
    version = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]["version"]
    program = program.resolve()
    with (
        tempfile.TemporaryDirectory(prefix="pigchrono-smoke-") as temporary,
        data_drive(Path(temporary).resolve(), program) as drive,
    ):
        root = Path(temporary).resolve()
        create_demo(root / "测试 片段", 12)
        frames = drive / "测试 片段"
        config, result_path = root / "manual.json", drive / "result.json"
        config.write_text(
            json.dumps(
                {
                    "workspace_dir": str(root),
                    "facilities_file": str(root / "facilities.json"),
                    "zones_file": str(root / "zones.json"),
                    "annotation": {"fps": 25},
                }
            ),
            encoding="utf-8",
        )
        process = subprocess.run(
            [
                str(program),
                "--smoke-test",
                "--smoke-test-output",
                str(result_path),
                "--config",
                str(config),
                "--clip-dir",
                str(frames),
            ],
            env={
                **os.environ,
                "QT_QPA_PLATFORM": "offscreen",
                # Synthetic install probe checks JavaScript/WASM, not GPU/model
                # performance. Never change production sandbox/graphics flags.
                "QTWEBENGINE_CHROMIUM_FLAGS": os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
                + " --disable-gpu --disable-dev-shm-usage",
            },
            text=True,
            capture_output=True,
            timeout=150,
        )
        if process.returncode or not result_path.is_file():
            raise RuntimeError(
                f"Application smoke test failed ({process.returncode}): "
                f"{process.stdout}\n{process.stderr}"
            )
        result = json.loads(result_path.read_text(encoding="utf-8"))
        if not result.get("ok") or result.get("frames") != 12 or result.get("version") != version:
            raise RuntimeError(f"Unexpected application smoke result: {result}")
        expected = drive / (frames.name + "__annotations.json")
        if Path(result["frame_dir"]) != frames or Path(result["annotation_path"]) != expected:
            raise RuntimeError(f"Application changed the selected data path: {result}")
        if not (result.get("gaze") or {}).get("ok"):
            raise RuntimeError(f"Installed gaze backend check missing: {result}")
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--program", required=True, type=Path)
    args = parser.parse_args(argv)
    print(json.dumps(smoke_desktop(args.program), ensure_ascii=False))


if __name__ == "__main__":
    main()
