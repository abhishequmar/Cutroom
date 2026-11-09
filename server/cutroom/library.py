"""The media bin of one project: `media.json` plus prepared files in `cache/`.

Each original file gets an ID (``v1`` for videos, ``s1`` for songs) that the
timeline uses as ``source``. Prepared files live in ``cache/<id>/``. They are
written under a temporary name and renamed when complete, so a file that exists
is whole, and anything missing after a restart is simply prepared again.
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from pydantic import Field

from .media.probe import MediaInfo, MediaKind
from .models import Model
from .store import write_atomic

MEDIA_FILE = "media.json"
CACHE_DIR = "cache"

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".mts", ".m2ts", ".webm", ".mxf", ".3gp"}
SONG_EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aif", ".aiff", ".wma"}

Status = Literal["queued", "working", "ready", "failed", "missing"]

# Prepared files, by kind. Optional ones may be absent (a silent clip has no speech or peaks).
VIDEO_FILES = {"proxy": "proxy.mp4", "thumb": "thumb.jpg", "filmstrip": "filmstrip.jpg", "peaks": "peaks.json", "speech": "speech.wav"}
SONG_FILES = {"audio": "audio.m4a", "peaks": "peaks.json"}
OPTIONAL_FILES = {"peaks", "speech"}
# Made by analysis, after prep; not part of "prepared".
ANALYSIS_FILES = {"video": {"analysis": "analysis.json", "contact": "contact.jpg"}, "song": {"analysis": "analysis.json"}}

AnalysisStatus = Literal["waiting", "working", "ready", "failed", "off"]


def kind_of(path: Path) -> MediaKind | None:
    ext = path.suffix.lower()
    if ext in VIDEO_EXTENSIONS:
        return "video"
    if ext in SONG_EXTENSIONS:
        return "song"
    return None


def scan(paths: Iterable[Path], recursive: bool = False) -> list[Path]:
    """Media files among ``paths``, expanding folders. Sorted by name within each folder."""
    found: list[Path] = []
    for p in paths:
        if p.is_dir():
            pattern = "**/*" if recursive else "*"
            found.extend(sorted((f for f in p.glob(pattern) if f.is_file() and kind_of(f)), key=lambda f: str(f).lower()))
        elif p.is_file() and kind_of(p):
            found.append(p)
    return found


class Prep(Model):
    """How the proxy was made, for the speed record."""

    encoder: str
    seconds: float
    speed: float  # times real time
    # Why a slower encoder was used, if one was.
    note: str | None = None


class Analysis(Model):
    """Progress of an item's analysis, separate from prep: a clip plays as soon as its proxy is ready."""

    status: AnalysisStatus = "waiting"
    step: str | None = None
    progress: float = Field(0.0, ge=0, le=1)
    error: str | None = None
    seconds: float | None = None
    # Whether someone talks in the clip (videos only).
    speech: bool | None = None


class MediaItem(Model):
    id: str
    kind: MediaKind
    name: str
    path: str
    size: int
    mtime: float
    info: MediaInfo | None = None
    status: Status = "queued"
    step: str | None = None
    progress: float = Field(0.0, ge=0, le=1)
    error: str | None = None
    prep: Prep | None = None
    filmstrip_frames: int | None = None
    analysis: Analysis = Field(default_factory=Analysis)

    def to_json_data(self) -> dict:
        return self.model_dump(mode="json", by_alias=True)


def _key(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(path))


class Library:
    """The single writer of one project's `media.json`. Safe to call from several threads."""

    def __init__(self, root: Path, items: list[MediaItem]) -> None:
        self.root = root
        self._items = {i.id: i for i in items}
        self._lock = threading.RLock()
        self._speech: dict[str, tuple[float, list[tuple[float, float]]]] = {}

    @classmethod
    def open(cls, root: Path) -> Library:
        path = root / MEDIA_FILE
        items: list[MediaItem] = []
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            items = [MediaItem.model_validate(d) for d in data.get("media", [])]
        return cls(root, items)

    @property
    def name(self) -> str:
        return self.root.name

    def _save(self) -> None:
        data = {"media": [i.to_json_data() for i in self._items.values()]}
        write_atomic(self.root / MEDIA_FILE, json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    # Reading

    def items(self) -> list[MediaItem]:
        with self._lock:
            return [i.model_copy(deep=True) for i in self._items.values()]

    def get(self, media_id: str) -> MediaItem | None:
        with self._lock:
            item = self._items.get(media_id)
            return item.model_copy(deep=True) if item else None

    def folder(self, media_id: str) -> Path:
        return self.root / CACHE_DIR / media_id

    def _names(self, item: MediaItem) -> dict[str, str]:
        return {**(VIDEO_FILES if item.kind == "video" else SONG_FILES), **ANALYSIS_FILES[item.kind]}

    def file(self, media_id: str, role: str) -> Path | None:
        """Path of a prepared or analysis file by role (``proxy``, ``contact``…), whether or not it exists yet."""
        item = self._items.get(media_id)
        if item is None:
            return None
        names = self._names(item)
        return self.folder(media_id) / names[role] if role in names else None

    def files(self, media_id: str) -> dict[str, Path]:
        """Prepared and analysis files that exist, by role."""
        item = self._items.get(media_id)
        if item is None:
            return {}
        names = self._names(item)
        out = {}
        for role, name in names.items():
            p = self.folder(media_id) / name
            if p.is_file():
                out[role] = p
        return out

    def complete(self, media_id: str) -> bool:
        item = self._items.get(media_id)
        if item is None:
            return False
        names = VIDEO_FILES if item.kind == "video" else SONG_FILES
        has_audio = item.kind == "song" or bool(item.info and item.info.has_audio)
        needed = [r for r in names if r not in OPTIONAL_FILES or (r == "peaks" and has_audio)]
        have = self.files(media_id)
        return all(role in have for role in needed)

    def analysed(self, media_id: str) -> bool:
        path = self.file(media_id, "analysis")
        return path is not None and path.is_file()

    def analysis(self, media_id: str) -> dict | None:
        """The full analysis, or None if there isn't one yet."""
        path = self.file(media_id, "analysis")
        if path is None or not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def speech(self) -> dict[str, list[tuple[float, float]]]:
        """Speech ranges of every analysed video, by ID. Re-read only when a file changes."""
        out: dict[str, list[tuple[float, float]]] = {}
        with self._lock:
            ids = [i.id for i in self._items.values() if i.kind == "video"]
        for media_id in ids:
            path = self.file(media_id, "analysis")
            try:
                mtime = path.stat().st_mtime if path else None
            except OSError:
                mtime = None
            if mtime is None:
                self._speech.pop(media_id, None)
                continue
            cached = self._speech.get(media_id)
            if cached is None or cached[0] != mtime:
                try:
                    data = self.analysis(media_id) or {}
                except (OSError, ValueError):
                    continue
                cached = (mtime, [(float(s), float(e)) for s, e in data.get("speechRanges", [])])
                self._speech[media_id] = cached
            out[media_id] = cached[1]
        return out

    def facts(self) -> dict[str, tuple[MediaKind, float | None, str, tuple[int, int] | None]]:
        """What commands need: kind, duration, display name and frame size (upright), by ID."""
        with self._lock:
            return {
                i.id: (
                    i.kind,
                    i.info.duration if i.info else None,
                    Path(i.name).stem,
                    i.info.display_size if i.info else None,
                )
                for i in self._items.values()
            }

    # Writing

    def add(self, paths: Iterable[Path]) -> tuple[list[MediaItem], list[MediaItem]]:
        """Add new files to the bin. Returns ``(added, already_there)``."""
        with self._lock:
            known = {_key(i.path): i for i in self._items.values()}
            added: list[MediaItem] = []
            existing: list[MediaItem] = []
            for p in paths:
                kind = kind_of(p)
                if kind is None:
                    continue
                if _key(p) in known:
                    existing.append(known[_key(p)].model_copy(deep=True))
                    continue
                stat = p.stat()
                item = MediaItem(
                    id=self._next_id("v" if kind == "video" else "s"),
                    kind=kind,
                    name=p.name,
                    path=str(p.resolve()),
                    size=stat.st_size,
                    mtime=stat.st_mtime,
                )
                self._items[item.id] = item
                known[_key(p)] = item
                added.append(item.model_copy(deep=True))
            if added:
                self._save()
            return added, existing

    def update(self, media_id: str, save: bool = True, **fields: object) -> MediaItem:
        """Change an item. Progress ticks pass ``save=False``: they only matter while running."""
        with self._lock:
            item = self._items[media_id]
            updated = MediaItem.model_validate({**item.model_dump(), **fields})
            self._items[media_id] = updated
            if save:
                self._save()
            return updated.model_copy(deep=True)

    def _next_id(self, prefix: str) -> str:
        pattern = re.compile(rf"^{prefix}(\d+)$")
        highest = 0
        for id_ in self._items:
            m = pattern.match(id_)
            if m:
                highest = max(highest, int(m.group(1)))
        return f"{prefix}{highest + 1}"
