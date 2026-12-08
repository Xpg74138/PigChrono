#!/usr/bin/env python3
"""Build a native Qt runtime folder, then optionally package a Debian archive.

Run on the target OS. An isolated gaze build environment is created automatically;
only its frozen runtime is shipped. --dry-run never writes or installs anything.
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import build_gaze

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
        "PigChrono",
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
    for distribution in ("PySide6", "PySide6_Essentials", "PySide6_Addons", "shiboken6", "Pillow"):
        command += ["--copy-metadata", distribution]
    if sys.platform == "win32":
        command += [
            "--icon",
            str(output / "app.ico"),
            "--version-file",
            str(output / "version-info.txt"),
        ]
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


def windows_version_info(path: Path, version: str):
    numbers = tuple(int(part) for part in version.split(".")) + (0,)
    text = f"""VSVersionInfo(
    ffi=FixedFileInfo(filevers={numbers!r}, prodvers={numbers!r}, mask=0x3f,
        flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
    kids=[StringFileInfo([StringTable('040904B0', [
        StringStruct('CompanyName', 'PigChrono project'),
        StringStruct('FileDescription', 'PigChrono pig behaviour annotation'),
        StringStruct('FileVersion', '{version}'),
        StringStruct('InternalName', 'PigChrono'),
        StringStruct('OriginalFilename', 'PigChrono.exe'),
        StringStruct('ProductName', 'PigChrono'),
        StringStruct('ProductVersion', '{version}')])]),
        VarFileInfo([VarStruct('Translation', [1033, 1200])])])
"""
    path.write_text(text, encoding="utf-8")


def make_deb(bundle: Path, destination: Path, version: str):
    if sys.platform != "linux" or platform.machine() not in {"x86_64", "amd64"}:
        raise RuntimeError("当前 .deb 配置只支持 Linux amd64；请在目标 Ubuntu 构建。")
    if not shutil.which("dpkg-deb"):
        raise RuntimeError("缺少 dpkg-deb。")
    if not version or any(c not in "0123456789.+~-" for c in version):
        raise ValueError("版本号无效。")
    with tempfile.TemporaryDirectory(prefix="pigchrono-deb-") as temporary:
        stage = Path(temporary)
        shutil.copytree(bundle, stage / "opt/pigchrono", symlinks=True)
        binaries = stage / "usr/bin"
        binaries.mkdir(parents=True)
        (binaries / "pigchrono").symlink_to("/opt/pigchrono/PigChrono")
        applications = stage / "usr/share/applications"
        applications.mkdir(parents=True)
        shutil.copy2(ROOT / "packaging/io.pigchrono.Annotator.desktop", applications)
        icons = stage / "usr/share/icons/hicolor/scalable/apps"
        icons.mkdir(parents=True)
        shutil.copy2(
            ROOT / "annot_pipeline/resources/app.svg", icons / "io.pigchrono.Annotator.svg"
        )
        control = stage / "DEBIAN"
        control.mkdir()
        # Runtime libraries still require verification on the minimum target OS.
        libc_version = platform.libc_ver()[1] or "2.35"
        content = (
            f"Package: pigchrono\nVersion: {version}\nArchitecture: amd64\n"
            "Maintainer: PigChrono project\nSection: science\nPriority: optional\n"
            f"Depends: libc6 (>= {libc_version}), libstdc++6, libgl1, libegl1, libgles2, "
            "libxkbcommon0, "
            "libxkbcommon-x11-0, libxcb-cursor0, libxcb-xinerama0, libxcb-icccm4, "
            "libxcb-image0, libxcb-keysyms1, libxcb-render-util0, libxcb-shape0, "
            "libxcb-xfixes0, libxcb-randr0, libfontconfig1, libfreetype6, "
            "libdbus-1-3, libwayland-client0, libportaudio2\n"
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
    parser.add_argument(
        "--gaze-python",
        type=Path,
        help="Reuse an existing gaze build environment instead of creating one",
    )
    args = parser.parse_args(argv)
    if args.version != VERSION:
        parser.error("--version 必须与 pyproject.toml 的版本一致。")
    output = args.output.resolve()
    if output == ROOT or ROOT in output.parents and output.parts[-1] in {"annot_pipeline", "tests"}:
        parser.error("请选择独立构建输出目录。")
    command = build_command(output)
    print(
        json.dumps(
            {
                "platform": sys.platform,
                "command": command,
                "gaze": {
                    "requirements": str(build_gaze.REQUIREMENTS),
                    "environment": str(args.gaze_python or output / "gaze/env"),
                    "destination": str(output / "dist/PigChrono/gaze-runtime"),
                },
                "deb": str(output / f"pigchrono_{args.version}_amd64.deb") if args.deb else None,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if args.dry_run:
        return 0
    if importlib.util.find_spec("PyInstaller") is None:
        parser.error("缺少构建依赖；先运行 python -m pip install '.[desktop-build]'。")
    marker = output / ".pigchrono-build"
    if output.exists() and any(output.iterdir()) and not marker.is_file():
        parser.error("输出目录非空且不是本工具创建的构建目录；请选择新的空目录。")
    output.mkdir(parents=True, exist_ok=True)
    marker.write_text("PigChrono generated build artifacts\n", encoding="utf-8")
    gaze_bundle = build_gaze.build(output / "gaze", args.gaze_python)
    if sys.platform == "win32":
        windows_icon(output / "app.ico")
        windows_version_info(output / "version-info.txt", args.version)
    subprocess.run(command, check=True, cwd=ROOT)
    bundle = output / "dist/PigChrono"
    shutil.copytree(gaze_bundle, bundle / "gaze-runtime", symlinks=True)
    shutil.copytree(ROOT / "packaging/licenses", bundle / "licenses", dirs_exist_ok=True)
    (bundle / "licenses/Python-COPYRIGHT.txt").write_text(sys.copyright + "\n", encoding="utf-8")
    build_gaze.smoke_runtime(bundle / "gaze-runtime" / build_gaze.runtime_name())
    if args.deb:
        make_deb(bundle, output / f"pigchrono_{args.version}_amd64.deb", args.version)
    print(f"Runtime folder: {bundle}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
