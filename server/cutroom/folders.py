"""Folder browsing for the import picker.

Lists only folders and the media files Cutroom can import, never file contents.
"""

from __future__ import annotations

import os
import string
from pathlib import Path

from .library import kind_of


class FolderError(ValueError):
    pass


def roots() -> list[dict]:
    """Starting points: the home folder, then each drive (Windows) or / elsewhere."""
    places = [{"name": "Home", "path": str(Path.home())}]
    if os.name == "nt":
        for letter in string.ascii_uppercase:
            drive = f"{letter}:\\"
            if os.path.isdir(drive):
                places.append({"name": f"{letter}:", "path": drive})
    else:
        places.append({"name": "/", "path": "/"})
    return places


def _hidden(entry: os.DirEntry) -> bool:
    if entry.name.startswith((".", "$")):
        return True
    attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    return bool(attrs & 0x2 or attrs & 0x4)  # FILE_ATTRIBUTE_HIDDEN / SYSTEM


def list_folder(path: str) -> dict:
    """Subfolders and importable media in ``path``, sorted by name."""
    folder = Path(path).expanduser()
    if not folder.is_absolute():
        raise FolderError("Give a full folder path")
    if not folder.is_dir():
        raise FolderError(f"There is no folder at {path}")
    dirs: list[dict] = []
    files: list[dict] = []
    try:
        entries = list(os.scandir(folder))
    except PermissionError as exc:
        raise FolderError(f"Windows won't let Cutroom open {path}") from exc
    for entry in entries:
        try:
            if _hidden(entry):
                continue
            if entry.is_dir(follow_symlinks=False):
                dirs.append({"name": entry.name, "path": entry.path})
            elif entry.is_file() and (kind := kind_of(Path(entry.name))):
                files.append({"name": entry.name, "path": entry.path, "kind": kind, "size": entry.stat().st_size})
        except OSError:
            continue
    parent = folder.parent if folder.parent != folder else None
    return {
        "path": str(folder),
        "parent": str(parent) if parent else None,
        "folders": sorted(dirs, key=lambda d: d["name"].lower()),
        "files": sorted(files, key=lambda f: f["name"].lower()),
    }
