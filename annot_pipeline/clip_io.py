"""Filesystem rules shared by frame loading and annotation transactions."""

import errno
import os
import sys
import time
from functools import wraps
from pathlib import Path


def clip_directory(path: Path) -> Path:
    # On Windows resolve() can turn a mapping into a UNC path or switch
    # volumes through a junction. Sidecars belong beside the selected folder.
    if sys.platform == "win32":
        return Path(os.path.abspath(path))
    return path.resolve(strict=True)


def file_path(path: Path) -> Path:
    """Use extended Windows paths for deep data folders, never for UI or IDs."""
    if sys.platform != "win32" or len(str(path).encode("utf-16-le")) < 2 * 248:
        return path
    absolute = os.path.abspath(path)
    if absolute.startswith(("\\\\?\\", "\\\\.\\")):
        return path
    if absolute.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:])
    return Path("\\\\?\\" + absolute)


def legacy_exists(path: Path) -> bool:
    # A legal clip + __annotations.json can still be too long with one of
    # the longer legacy suffixes. Only skip a file we can verify is absent.
    try:
        return path.exists()
    except OSError as exc:
        if exc.errno != errno.ENAMETOOLONG and getattr(exc, "winerror", None) != 206:
            raise
        if path in path.parent.iterdir():
            raise
        return False


def _sharing_error(exc: OSError) -> bool:
    # CRT open() can lose the Windows error code and report only EACCES.
    code = getattr(exc, "winerror", None)
    return code in (5, 32, 33) or (
        sys.platform == "win32" and code is None and isinstance(exc, PermissionError)
    )


def retry_sharing_errors(operation):
    """Retry only repeatable reads or a complete conflict-checked save."""

    @wraps(operation)
    def attempt(*args, **kwargs):
        for delay in (0.04, 0.08, 0.16):
            try:
                return operation(*args, **kwargs)
            except OSError as exc:
                if not _sharing_error(exc):
                    raise
                time.sleep(delay)
        return operation(*args, **kwargs)

    return attempt
