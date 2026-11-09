"""The open project, and the one path every change takes: run, save, broadcast.

Writes are serialised by an asyncio lock, so broadcasts go out in version order
and a client that connects mid-stream gets its snapshot before any later change.
File work runs in a worker thread so the event loop stays responsive.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from anyio import to_thread

from . import commands
from .hub import Client, Hub, Message
from .models import Format, Timeline, Who
from .store import HistoryEntry, Store, StoreError, list_projects

ACTIVITY_ON_CONNECT = 50


class NoProject(StoreError):
    """Raised when an edit arrives before any project is open."""


class Editor:
    def __init__(self, projects_dir: Path) -> None:
        self.projects_dir = projects_dir
        self.hub = Hub()
        self.store: Store | None = None
        self._lock = asyncio.Lock()

    # Projects

    def projects(self) -> list[str]:
        return list_projects(self.projects_dir)

    def open_latest(self) -> None:
        """Open the most recently edited project, if there is one. Called at startup."""
        names = self.projects()
        if names:
            self.store = Store.open(self.projects_dir, names[0])

    async def create_project(self, name: str, format: Format | None, by: Who) -> Store:
        async with self._lock:
            store = await to_thread.run_sync(lambda: Store.create(self.projects_dir, name, format, by))
            self._switch(store)
            return store

    async def open_project(self, name: str) -> Store:
        async with self._lock:
            store = await to_thread.run_sync(Store.open, self.projects_dir, name)
            self._switch(store)
            return store

    def _switch(self, store: Store) -> None:
        self.store = store
        self.hub.broadcast(self.state_message(), self.state_message)

    def require_store(self) -> Store:
        if self.store is None:
            raise NoProject("No project is open. Create or open one first.")
        return self.store

    # Reading

    def state(self) -> dict:
        """Everything a client needs to draw the editor from scratch."""
        store = self.store
        if store is None:
            return {"project": None, "timeline": None, "activity": [], "undo": None, "redo": None}
        history = store.history()
        return {
            "project": store.name,
            "timeline": store.timeline().to_json_data(),
            "activity": [_entry(e) for e in history[-ACTIVITY_ON_CONNECT:]],
            **self._undo_redo(store),
        }

    def state_message(self) -> Message:
        return {"type": "state", **self.state()}

    def timeline(self) -> Timeline:
        return self.require_store().timeline()

    def activity(self, since: int | None) -> list[dict]:
        return [_entry(e) for e in self.require_store().history(since)]

    @staticmethod
    def _undo_redo(store: Store) -> dict:
        u, r = store.can_undo(), store.can_redo()
        return {"undo": _entry(u) if u else None, "redo": _entry(r) if r else None}

    # Live clients

    async def connect(self) -> Client:
        async with self._lock:
            client = self.hub.connect()
            client.queue.put_nowait(self.state_message())
            return client

    def disconnect(self, client: Client) -> None:
        self.hub.disconnect(client)

    # Writing

    async def run(
        self, cmds: list[commands.AnyCommand], by: Who, label: str | None = None
    ) -> HistoryEntry:
        async with self._lock:
            store = self.require_store()
            details: list[str] = []

            def change(t: Timeline) -> None:
                details.extend(commands.run_all(t, cmds, by))

            entry = await to_thread.run_sync(
                lambda: store.apply(
                    change,
                    by,
                    lambda: commands.summarise(details, label),
                    details if len(cmds) > 1 else None,
                )
            )
            self._announce(store, entry)
            return entry

    async def undo(self, by: Who, override: bool = False) -> HistoryEntry:
        async with self._lock:
            store = self.require_store()
            target = store.can_undo()
            if target is not None:
                self._guard(target, by, override, "undo")
            entry = await to_thread.run_sync(store.undo, by)
            self._announce(store, entry)
            return entry

    async def redo(self, by: Who, override: bool = False) -> HistoryEntry:
        async with self._lock:
            store = self.require_store()
            target = store.can_redo()
            if target is not None:
                self._guard(target, by, override, "redo")
            entry = await to_thread.run_sync(store.redo, by)
            self._announce(store, entry)
            return entry

    @staticmethod
    def _guard(target: HistoryEntry, by: Who, override: bool, verb: str) -> None:
        if by == "claude" and target.who == "you" and not override:
            raise commands.CommandError(
                f"The next step to {verb} is your own edit ({target.label}), so Claude leaves it. "
                "Send override: true only if the user asked for this."
            )

    def _announce(self, store: Store, entry: HistoryEntry) -> None:
        self.hub.broadcast(self.change_message(store, entry), self.state_message)

    def change_message(self, store: Store, entry: HistoryEntry) -> Message:
        return {
            "type": "change",
            "project": store.name,
            "entry": _entry(entry),
            "timeline": store.timeline().to_json_data(),
            **self._undo_redo(store),
        }


def _entry(e: HistoryEntry) -> dict:
    return e.model_dump(mode="json", exclude_none=True)
