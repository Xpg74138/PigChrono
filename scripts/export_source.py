#!/usr/bin/env python3
"""Export only publishable source files; never recurse into local datasets."""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "README.md",
    "README.en.md",
    "LICENSE",
    "CONTRIBUTING.md",
    "pyproject.toml",
    ".gitignore",
    ".gitattributes",
    "MANIFEST.in",
    "annotate_desktop.py",
    "annotate_behaviors_manual.py",
    "configs/manual.example.json",
    "configs/facilities.example.json",
    "scripts/build_desktop.py",
    "scripts/build_windows_installer.ps1",
    "scripts/check_release.py",
    "scripts/convert_annotations_json.py",
    "scripts/create_demo.py",
    "scripts/export_source.py",
    "scripts/smoke_desktop.py",
}
SOURCE_DIRS = ("annot_pipeline", "tests", "packaging", ".github", "docs")
SUFFIXES = {
    "annot_pipeline": {".py", ".svg", ".otf", ".txt", ".html", ".js"},
    "tests": {".py"},
    "packaging": {".desktop", ".iss", ".txt"},
    ".github": {".yml", ".md"},
    "docs": {".md", ".png", ".svg"},
}


def source_files(root: Path = ROOT) -> list[Path]:
    result = {root / name for name in FILES if (root / name).is_file()}
    for directory in SOURCE_DIRS:
        for path in (root / directory).rglob("*"):
            if (
                path.is_file()
                and path.suffix in SUFFIXES[directory]
                and "__pycache__" not in path.parts
            ):
                result.add(path)
    for path in result:
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"Refusing a source symlink or out-of-tree file: {path}")
    return sorted(result)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist/pigchrono-source.zip")
    parser.add_argument(
        "--list", action="store_true", help="Print paths without creating an archive"
    )
    args = parser.parse_args(argv)
    files = source_files()
    if args.list:
        print("\n".join(str(p.relative_to(ROOT)) for p in files))
        return
    target = args.output.expanduser().resolve()
    if target.exists():
        parser.error("Output already exists; choose a new path. No files were overwritten.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, str(Path("pigchrono") / path.relative_to(ROOT)))
    print(f"Exported {len(files)} source files: {target}")


if __name__ == "__main__":
    main()
