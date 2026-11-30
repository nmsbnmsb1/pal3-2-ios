"""Locate pal3-2-ios's disposable build and Xcode workspace on macOS local storage."""
from __future__ import annotations

from pathlib import Path
import subprocess


def darwin_temp_base() -> Path:
    output = subprocess.check_output(
        ["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], text=True,
    ).strip()
    path = Path(output)
    if not path.is_absolute() or not path.is_dir():
        raise OSError(f"Invalid macOS user temporary directory: {output!r}")
    resolved = path.resolve()
    if len(resolved.parts) < 4:
        raise OSError(f"Refusing to use unexpected temporary root: {resolved}")
    return resolved


def local_work_root(*, create: bool = False) -> Path:
    """Return <DARWIN_USER_TEMP_DIR>/pal3 on the local macOS filesystem."""
    path = darwin_temp_base() / "pal3"
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise OSError(f"Expected a real local build directory: {path}")
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    return path


def xcode_cache(root: Path | None = None, *, create: bool = False) -> Path:
    """Return <DARWIN_USER_TEMP_DIR>/pal3/xcode for Xcode DerivedData and module caches."""
    del root
    base = local_work_root(create=create)
    xcode_dir = base / "xcode"
    if xcode_dir.is_symlink() or (xcode_dir.exists() and not xcode_dir.is_dir()):
        raise OSError(f"Expected a real Xcode cache directory: {xcode_dir}")
    if create:
        xcode_dir.mkdir(mode=0o700, exist_ok=True)
    return xcode_dir


def display_path(path: Path, root: Path) -> str:
    """Format a path relative to project root when inside it, else as full path."""
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)
