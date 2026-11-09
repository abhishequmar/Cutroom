"""Project storage: `timeline.json`, one snapshot per version, and a shared undo history.

Layout of ``projects/<name>/``::

    timeline.json          the current timeline (the server is its only writer)
    versions/000042.json   the timeline as it was at version 42
    history.jsonl          one line per version: who made it, what it was, and when

Every change, including undo and redo, makes a new version, so the history only
ever grows. Undo is linear and shared by you and Claude: it steps back through
the most recent edit that hasn't been undone yet, whoever made it.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from .models import Format, Timeline, Who

EntryKind = Literal["create", "edit", "undo", "redo"]

PROJECT_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
TIMELINE_FILE = "timeline.json"
HISTORY_FILE = "history.jsonl"
VERSIONS_DIR = "versions"


class StoreError(Exception):
    """A request the store can't carry out, with a message fit for the activity feed."""


class ProjectNotFound(StoreError):
    pass


class HistoryEntry(BaseModel):
    version: int
    kind: EntryKind
    who: Who
    label: str
    at: str
    # For undo/redo: the edit version being undone or redone.
    target: int | None = None
    # For an edit made of several commands: one line per command.
    details: list[str] | None = None


def check_project_name(name: str) -> str:
    if not PROJECT_NAME.match(name):
        raise StoreError(
            "Project names use lowercase letters, numbers, - and _, "
            f"start with a letter or number, and are at most 64 characters (got {name!r})"
        )
    return name


def undo_stacks(entries: list[HistoryEntry]) -> tuple[list[int], list[int]]:
    """Replay the history to find which edits can be undone and which redone.

    Returns ``(undo, redo)``, each a stack of edit versions with the next one last.
    """
    undo: list[int] = []
    redo: list[int] = []
    for e in entries:
        if e.kind == "edit":
            undo.append(e.version)
            redo.clear()
        elif e.kind == "undo" and undo and undo[-1] == e.target:
            redo.append(undo.pop())
        elif e.kind == "redo" and redo and redo[-1] == e.target:
            undo.append(redo.pop())
    return undo, redo


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _write_atomic(path: Path, text: str) -> None:
    """Write via a temp file and rename, so a crash never leaves a half-written file."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    # On Windows the rename fails briefly if another process (antivirus, indexer)
    # has the target open, so retry a few times before giving up.
    for attempt in range(10):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.05)


def _dump(timeline: Timeline) -> str:
    return json.dumps(timeline.to_json_data(), indent=2, ensure_ascii=False) + "\n"


class Store:
    """The single writer of one project's timeline. Safe to call from several threads."""

    def __init__(self, root: Path, timeline: Timeline, history: list[HistoryEntry]) -> None:
        self.root = root
        self._timeline = timeline
        self._history = history
        self._undo, self._redo = undo_stacks(history)
        self._lock = threading.RLock()

    # Opening and creating

    @classmethod
    def create(
        cls, projects_dir: Path, name: str, format: Format | None = None, who: Who = "app"
    ) -> Store:
        check_project_name(name)
        root = projects_dir / name
        if (root / TIMELINE_FILE).exists():
            raise StoreError(f"A project called {name!r} already exists")
        (root / VERSIONS_DIR).mkdir(parents=True, exist_ok=True)
        timeline = Timeline(project=name, version=0, format=format or Format())
        entry = HistoryEntry(version=0, kind="create", who=who, label="Created the project", at=_now())
        store = cls(root, timeline, [])
        store._save(timeline, entry)
        return store

    @classmethod
    def open(cls, projects_dir: Path, name: str) -> Store:
        check_project_name(name)
        root = projects_dir / name
        history = cls._read_history(root)
        if not history:
            raise ProjectNotFound(f"No project called {name!r}")
        latest = history[-1].version
        timeline = cls._read_current(root, latest)
        return cls(root, timeline, history)

    @staticmethod
    def _read_history(root: Path) -> list[HistoryEntry]:
        path = root / HISTORY_FILE
        if not path.is_file():
            return []
        entries: list[HistoryEntry] = []
        torn = False
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                entries.append(HistoryEntry.model_validate_json(line))
            except ValidationError:
                # A torn last line from a crash mid-append; everything before it is intact.
                torn = True
                break
        if torn:
            # Drop the torn line now, or the next append would be glued onto it.
            _write_atomic(path, "".join(e.model_dump_json() + "\n" for e in entries))
        return entries

    @staticmethod
    def _read_current(root: Path, latest: int) -> Timeline:
        """Load timeline.json, falling back to the newest snapshot if it is missing or stale."""
        try:
            current = Timeline.model_validate_json((root / TIMELINE_FILE).read_text(encoding="utf-8"))
            if current.version == latest:
                return current
        except (OSError, ValidationError):
            pass
        snapshot = root / VERSIONS_DIR / f"{latest:06d}.json"
        return Timeline.model_validate_json(snapshot.read_text(encoding="utf-8"))

    # Reading

    @property
    def name(self) -> str:
        return self.root.name

    @property
    def version(self) -> int:
        return self._timeline.version

    def timeline(self) -> Timeline:
        """A copy of the current timeline; changing it doesn't touch the store."""
        with self._lock:
            return self._timeline.model_copy(deep=True)

    def get_version(self, version: int) -> Timeline:
        if not 0 <= version <= self.version:
            raise StoreError(f"There is no version {version}; the latest is {self.version}")
        path = self.root / VERSIONS_DIR / f"{version:06d}.json"
        return Timeline.model_validate_json(path.read_text(encoding="utf-8"))

    def history(self, since: int | None = None) -> list[HistoryEntry]:
        """History entries, oldest first. With ``since``, only versions after it."""
        with self._lock:
            entries = self._history if since is None else [e for e in self._history if e.version > since]
            return [e.model_copy() for e in entries]

    def _entry(self, version: int) -> HistoryEntry:
        return next(e for e in self._history if e.version == version)

    def can_undo(self) -> HistoryEntry | None:
        """The edit that undo would reverse, if any."""
        with self._lock:
            return self._entry(self._undo[-1]).model_copy() if self._undo else None

    def can_redo(self) -> HistoryEntry | None:
        """The edit that redo would bring back, if any."""
        with self._lock:
            return self._entry(self._redo[-1]).model_copy() if self._redo else None

    # Writing

    def apply(
        self,
        change: Callable[[Timeline], Timeline | None],
        who: Who,
        label: str | Callable[[], str],
        details: list[str] | None = None,
    ) -> HistoryEntry:
        """Apply ``change`` to a copy of the current timeline and save it as the next version.

        ``change`` may edit the copy in place (returning None) or return a new timeline.
        It runs under the store lock, so it always sees the latest state. If it raises,
        or the result is invalid, nothing is saved. ``label`` may be a callable, read
        after ``change`` runs, for labels that depend on what the change did.
        """
        with self._lock:
            draft = self._timeline.model_copy(deep=True)
            result = change(draft)
            new = result if result is not None else draft
            text = label() if callable(label) else label
            entry = HistoryEntry(
                version=self.version + 1, kind="edit", who=who, label=text, at=_now(), details=details
            )
            self._commit(new, entry)
            self._undo.append(entry.version)
            self._redo.clear()
            return entry.model_copy()

    def undo(self, who: Who) -> HistoryEntry:
        with self._lock:
            if not self._undo:
                raise StoreError("Nothing to undo")
            target = self._undo[-1]
            # Edit N was applied to version N-1, so undoing it restores N-1.
            restored = self.get_version(target - 1)
            entry = HistoryEntry(
                version=self.version + 1,
                kind="undo",
                who=who,
                label=f"Undid: {self._entry(target).label}",
                at=_now(),
                target=target,
            )
            self._commit(restored, entry)
            self._redo.append(self._undo.pop())
            return entry.model_copy()

    def redo(self, who: Who) -> HistoryEntry:
        with self._lock:
            if not self._redo:
                raise StoreError("Nothing to redo")
            target = self._redo[-1]
            restored = self.get_version(target)
            entry = HistoryEntry(
                version=self.version + 1,
                kind="redo",
                who=who,
                label=f"Redid: {self._entry(target).label}",
                at=_now(),
                target=target,
            )
            self._commit(restored, entry)
            self._undo.append(self._redo.pop())
            return entry.model_copy()

    def _commit(self, timeline: Timeline, entry: HistoryEntry) -> None:
        data = timeline.to_json_data()
        data["version"] = entry.version
        data["project"] = self.name
        try:
            # Re-validate from plain data so in-place edits that skipped validation are caught.
            checked = Timeline.model_validate(data)
        except ValidationError as exc:
            raise StoreError(explain(exc)) from exc
        self._save(checked, entry)

    def _save(self, timeline: Timeline, entry: HistoryEntry) -> None:
        text = _dump(timeline)
        # Snapshot first, then the log line, then timeline.json. If the server stops
        # partway, open() still finds a consistent state from the history and snapshots.
        _write_atomic(self.root / VERSIONS_DIR / f"{entry.version:06d}.json", text)
        with (self.root / HISTORY_FILE).open("a", encoding="utf-8") as f:
            f.write(entry.model_dump_json() + "\n")
        _write_atomic(self.root / TIMELINE_FILE, text)
        self._timeline = timeline
        self._history.append(entry)


def list_projects(projects_dir: Path) -> list[str]:
    """Project names, most recently edited first."""
    if not projects_dir.is_dir():
        return []
    found = [
        (p.stat().st_mtime, p.parent.name)
        for p in projects_dir.glob(f"*/{HISTORY_FILE}")
        if PROJECT_NAME.match(p.parent.name)
    ]
    return [name for _, name in sorted(found, reverse=True)]


def explain(exc: ValidationError) -> str:
    """Turn Pydantic's errors into one readable line."""
    parts = []
    for err in exc.errors():
        where = ".".join(str(p) for p in err["loc"])
        msg = err["msg"].removeprefix("Value error, ")
        parts.append(f"{where}: {msg}" if where else msg)
    return "; ".join(parts)
