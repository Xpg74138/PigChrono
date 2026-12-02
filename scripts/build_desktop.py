#!/usr/bin/env python3
"""Build a native Qt runtime folder, then optionally package a Debian archive.

Run on the target OS; never claim cross-compilation or install build dependencies
implicitly. --dry-run prints commands without generating artifacts or writing data.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def build_command(output: Path) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "PigLabel",
        "--paths",
        str(ROOT),
        "--distpath",
        str(output / "dist"),
        "--workpath",
        str(output / "work"),
        "--specpath",
        str(output),
        "--add-data",
        str(ROOT / "annot_pipeline/resources") + os.pathsep + "annot_pipeline/resources",
        "--add-data",
        str(ROOT / "LICENSE") + os.pathsep + "licenses",
    ]
    if sys.platform == "win32":
        command += ["--icon", str(output / "app.ico")]
    command += [str(ROOT / "annotate_desktop.py")]
    return command


def windows_icon(path: Path):
    from io import BytesIO

    from PIL import Image
    from PySide6.QtCore import QBuffer, QIODevice, Qt
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    image = QImage(256, 256, QImage.Format_ARGB32)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    QSvgRenderer(str(ROOT / "annot_pipeline/resources/app.svg")).render(painter)
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    Image.open(BytesIO(bytes(buffer.data()))).save(
        path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (256, 256)]
    )
    _ = app


def make_deb(bundle: Path, destination: Path, version: str):
    if sys.platform != "linux" or platform.machine() not in {"x86_64", "amd64"}:
        raise RuntimeError("当前 .deb 配置只支持 Linux amd64；请在目标 Ubuntu 构建。")
    if not shutil.which("dpkg-deb"):
        raise RuntimeError("缺少 dpkg-deb。")
    if not version or any(c not in "0123456789.+~-" for c in version):
        raise ValueError("版本号无效。")
    with tempfile.TemporaryDirectory(prefix="piglabel-deb-") as temporary:
        stage = Path(temporary)
        shutil.copytree(bundle, stage / "opt/piglabel")
        applications = stage / "usr/share/applications"
        applications.mkdir(parents=True)
        shutil.copy2(ROOT / "packaging/io.piglabel.Annotator.desktop", applications)
        icons = stage / "usr/share/icons/hicolor/scalable/apps"
        icons.mkdir(parents=True)
        shutil.copy2(ROOT / "annot_pipeline/resources/app.svg", icons / "io.piglabel.Annotator.svg")
        control = stage / "DEBIAN"
        control.mkdir()
        # Runtime libraries still require verification on the minimum target OS.
        libc_version = platform.libc_ver()[1] or "2.35"
        content = (
            f"Package: piglabel\nVersion: {version}\nArchitecture: amd64\n"
            "Maintainer: PigLabel project\nSection: science\nPriority: optional\n"
            f"Depends: libc6 (>= {libc_version}), libstdc++6, libgl1, libegl1, libxkbcommon0, "
            "libxcb-cursor0, libxcb-xinerama0, libdbus-1-3, libwayland-client0\n"
            "Description: SEG-based posture and relation annotation workbench\n"
        )
        # Generated package metadata, not source/configuration editing.
        (control / "control").write_text(content, encoding="utf-8")
        subprocess.run(
            ["dpkg-deb", "--root-owner-group", "--build", str(stage), str(destination)], check=True
        )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "build/desktop")
    parser.add_argument("--deb", action="store_true")
    parser.add_argument("--version", default=VERSION)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    output = args.output.resolve()
    if output == ROOT or ROOT in output.parents and output.parts[-1] in {"annot_pipeline", "tests"}:
        parser.error("请选择独立构建输出目录。")
    command = build_command(output)
    print(
        json.dumps(
            {
                "platform": sys.platform,
                "command": command,
                "deb": str(output / f"piglabel_{args.version}_amd64.deb") if args.deb else None,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if args.dry_run:
        return 0
    if importlib.util.find_spec("PyInstaller") is None:
        parser.error("缺少构建依赖；先运行 python -m pip install '.[desktop-build]'。")
    marker = output / ".piglabel-build"
    if output.exists() and any(output.iterdir()) and not marker.is_file():
        parser.error("输出目录非空且不是本工具创建的构建目录；请选择新的空目录。")
    output.mkdir(parents=True, exist_ok=True)
    marker.write_text("PigLabel generated build artifacts\n", encoding="utf-8")
    if sys.platform == "win32":
        windows_icon(output / "app.ico")
    subprocess.run(command, check=True, cwd=ROOT)
    bundle = output / "dist/PigLabel"
    if args.deb:
        make_deb(bundle, output / f"piglabel_{args.version}_amd64.deb", args.version)
    print(f"Runtime folder: {bundle}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
