"""Installed/frozen app resources and user-writable desktop configuration."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtGui import QFontDatabase

from annot_pipeline import annotations as data

RESOURCES = Path(__file__).resolve().parent / "resources"
_fonts_loaded = False


def install_fonts():
    global _fonts_loaded
    if not _fonts_loaded:
        for path in sorted((RESOURCES / "fonts").glob("*.otf")):
            QFontDatabase.addApplicationFont(str(path))
        _fonts_loaded = True


def default_config() -> str:
    """Source checkout uses examples; installed app never writes its install dir."""
    relative = Path("configs/manual.example.json")
    if relative.is_file():
        return str(relative)
    checkout = Path(__file__).resolve().parents[1] / relative
    if checkout.is_file():
        return str(checkout)
    directory = Path(QStandardPaths.writableLocation(QStandardPaths.AppConfigLocation))
    path = directory / "manual.json"
    if not path.exists():
        config = {
            "workspace_dir": str(
                Path(QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation))
                / "workspace"
            ),
            "facilities_file": str(directory / "facilities.json"),
            "zones_file": str(directory / "zones.json"),
            "annotation": {"pig_labels": ["pig", "pigs", "swine", "piglet", "猪", "猪只"]},
        }
        data.atomic_json(path, config)
    return str(path)
