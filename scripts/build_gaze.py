#!/usr/bin/env python3
"""Freeze the gaze backend on the target OS, without opening a camera.

By default, create an isolated build venv and install the pinned requirements.
--python reuses an explicitly supplied build interpreter instead. Only the frozen
runtime is shipped, not the build venv or a machine-specific virtual environment.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "packaging/gaze-requirements.txt"


def runtime_name():
    return "PigChronoGaze.exe" if sys.platform == "win32" else "PigChronoGaze"


def build_command(output: Path, python: Path) -> list[str]:
    command = [
        str(python),
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--console",
        "--paths",
        str(ROOT),
        "--name",
        "PigChronoGaze",
        "--distpath",
        str(output / "dist"),
        "--workpath",
        str(output / "work"),
        "--specpath",
        str(output),
    ]
    # Collect data/model files and native libraries; do not depend on runtime
    # downloads or fragile automatic discovery of dynamically loaded binaries.
    for package in ("gazefollower", "mediapipe", "MNN"):
        command += ["--collect-data", package, "--collect-binaries", package]
    command += [
        "--hidden-import",
        "MNN.expr",
        "--hidden-import",
        "MNN.nn",
        "--recursive-copy-metadata",
        "gazefollower",
    ]
    for distribution in (
        "gazefollower",
        "mediapipe",
        "MNN",
        "numpy",
        "opencv-python",
        "opencv-contrib-python",
        "pandas",
        "pygame",
        "screeninfo",
        "setuptools",
    ):
        command += ["--copy-metadata", distribution]
    for package in ("PySide6", "PyQt5", "PyQt6", "torch", "tensorflow", "jax", "IPython"):
        command += ["--exclude-module", package]
    if sys.platform == "win32":
        command += ["--hide-console", "hide-early"]
    command += [str(ROOT / "annot_pipeline/gaze_worker.py")]
    return command


def build(output: Path, python: Path | None = None, dry_run=False) -> Path:
    output = output.resolve()
    # Resolving a venv's python symlink would escape into the base interpreter.
    interpreter = (
        python.expanduser().absolute()
        if python
        else output / "env" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    )
    bundle = output / "dist/PigChronoGaze"
    command = build_command(output, interpreter)
    print(
        json.dumps(
            {
                "gaze_command": command,
                "requirements": str(REQUIREMENTS),
                "gaze_bundle": str(bundle),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if dry_run:
        return bundle
    marker = output / ".pigchrono-gaze-build"
    if output == ROOT or (output.exists() and any(output.iterdir()) and not marker.is_file()):
        raise ValueError("眼动构建目录非空且未标记；请选择新的独立目录。")
    output.mkdir(parents=True, exist_ok=True)
    marker.write_text("PigChrono generated gaze build artifacts\n", encoding="utf-8")
    if python is None:
        venv.EnvBuilder(with_pip=True).create(output / "env")
        subprocess.run(
            [
                str(interpreter),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "-r",
                str(REQUIREMENTS),
            ],
            check=True,
        )
    # Build-time probe loads both models and runs inference with bundled public
    # example images. It deliberately never constructs VideoCapture.
    environment = {
        **os.environ,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "SDL_VIDEODRIVER": "dummy",
        "SDL_AUDIODRIVER": "dummy",
        "MPLBACKEND": "Agg",
        "PYGAME_HIDE_SUPPORT_PROMPT": "1",
        "MPLCONFIGDIR": str(output / "matplotlib-cache"),
        "PYINSTALLER_CONFIG_DIR": str(output / "pyinstaller-cache"),
    }
    subprocess.run(
        [str(interpreter), str(ROOT / "annot_pipeline/gaze_worker.py"), "--self-test"],
        check=True,
        env=environment,
        cwd=output,
    )
    subprocess.run(command, check=True, cwd=ROOT, env=environment)
    shutil.copy2(ROOT / "packaging/INSTALLER-NOTICES.txt", bundle / "THIRD_PARTY_NOTICES.txt")
    copy_runtime_notices(bundle, interpreter)
    smoke_runtime(bundle / runtime_name())
    return bundle


def copy_runtime_notices(bundle: Path, interpreter: Path):
    # pygame's wheel keeps its LGPL text outside dist-info; copying metadata
    # alone omits it. Query paths without importing pygame or camera libraries.
    code = (
        "import importlib.metadata,json,sys; "
        "d=importlib.metadata.distribution('pygame'); "
        "print(json.dumps({'pygame':str(d.locate_file('pygame/docs/generated/LGPL.txt')),"
        "'copyright':sys.copyright}))"
    )
    info = json.loads(subprocess.check_output([str(interpreter), "-c", code], text=True))
    licenses = bundle / "licenses"
    shutil.copytree(ROOT / "packaging/licenses", licenses, dirs_exist_ok=True)
    shutil.copy2(info["pygame"], licenses / "pygame-LGPL-2.1.txt")
    (licenses / "Python-COPYRIGHT.txt").write_text(info["copyright"] + "\n", encoding="utf-8")


def smoke_runtime(program: Path):
    process = subprocess.run(
        [str(program), "--self-test"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        cwd=program.parent,
        env={
            **os.environ,
            "SDL_VIDEODRIVER": "dummy",
            "SDL_AUDIODRIVER": "dummy",
            "PYTHONNOUSERSITE": "1",
            "MPLBACKEND": "Agg",
            "PYGAME_HIDE_SUPPORT_PROMPT": "1",
        },
    )
    if process.returncode:
        raise RuntimeError(f"内置眼动后端检查失败：{process.stdout}\n{process.stderr[-4000:]}")
    lines = [json.loads(line) for line in process.stdout.splitlines() if line.strip()]
    if (
        len(lines) != 1
        or not lines[0].get("ok")
        or lines[0].get("camera_opened") is not False
        or lines[0].get("protocol") != 3
        or lines[0].get("clock") != "perf_counter_ns"
    ):
        raise RuntimeError(f"内置眼动后端返回无效检查结果：{lines}")
    print(json.dumps(lines[0], ensure_ascii=False))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "build/gaze")
    parser.add_argument("--python", type=Path, help="Reuse an existing gaze build environment")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    build(args.output, args.python, args.dry_run)


if __name__ == "__main__":
    main()
