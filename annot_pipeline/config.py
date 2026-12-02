from __future__ import annotations

import json
from pathlib import Path


def discover_project_root(config_path: Path) -> Path:
    resolved = config_path.resolve()
    for candidate in [resolved.parent, *resolved.parent.parents]:
        if (candidate / "pyproject.toml").exists():
            return candidate
    return resolved.parent


def load_config(config_path: str | Path) -> dict:
    path = Path(config_path)
    with path.open("r", encoding="utf-8") as fh:
        config = json.load(fh)
    config["_config_path"] = str(path.resolve())
    config["_project_root"] = str(discover_project_root(path))
    return config


def resolve_project_path(config: dict, value: str | Path) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return Path(config["_project_root"]) / path
