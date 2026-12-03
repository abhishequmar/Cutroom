"""The open project, and the one path every change takes: run, save, broadcast.

Writes are serialised by an asyncio lock, so broadcasts go out in version order
and a client that connects mid-stream gets its snapshot before any later change.
File work runs in a worker thread so the event loop stays responsive.

Media prep runs on the job queue's own thread; its updates are handed to the
event loop with ``call_soon_threadsafe`` before they reach the hub.

Each clip's ``speech`` flag (what ducking listens to) follows the analysis: it is
set in the same version as any edit, and when an analysis finishes for a clip
already on the timeline, the app saves one version that updates it.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from anyio import to_thread

from . import commands, renders, stills
from .hub import Client, Hub, Message
from .jobs import JobQueue
from .library import Analysis, Library, MediaItem, scan
from .media import analysis, ffmpeg
from .media import export
from .media.ffmpeg import Tools
from .media.probe import ProbeError
from .renders import Exporter, Render, RenderBook
from .models import Format, Timeline, Who, all_ids
from .selection import Selection, resolve
from .store import HistoryEntry, Store, StoreError, list_projects

ACTIVITY_ON_CONNECT = 50
PROBE_THREADS = 4
MAX_IMPORT = 2000


class NoProject(StoreError):
    """Raised when an edit arrives before any project is open."""


class MediaNotFound(StoreError):
    """An ID that isn't in the bin."""


class ProjectChanged(StoreError):
    """An edit meant for a project that is no longer the open one."""


class Editor:
    def __init__(self, projects_dir: Path, tools: Tools | None = None) -> None:
        self.projects_dir = projects_dir
        self.hub = Hub()
        self.store: Store | None = None
        self.library: Library | None = None
        self.tools = tools
        self._books: dict[Path, RenderBook] = {}
        self.exporter = Exporter(tools, self._render_update, self.book)
        self.jobs = JobQueue(tools, self._job_update, self._job_analysed, self.exporter.run)
        self._lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._selection: Selection | None = None

    # Lifecycle

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self.jobs.start()
        if self.library is not None:
            self._resume(self.library)

    def stop(self) -> None:
        self.jobs.stop()

    # Projects

    def projects(self) -> list[str]:
        return list_projects(self.projects_dir)

    def open_latest(self) -> None:
        """Open the most recently edited project, if there is one. Called at startup."""
        names = self.projects()
        if names:
            self._set_project(Store.open(self.projects_dir, names[0]))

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

    def _set_project(self, store: Store) -> None:
        self.store = store
        self.library = Library.open(store.root)
        self._selection = None
        if self._loop is not None:
            self._resume(self.library)

    def _resume(self, library: Library) -> None:
        """Queue unfinished prep and analysis, then exports left queued or cut off by a restart."""
        self.jobs.resume(library)
        book = self.book(library.root)
        for r in book.unfinished():
            if r.status == "working":
                book.update(r.id, status="queued", step=None, progress=0.0)
            self.jobs.add_render(library, r.id)

    def _switch(self, store: Store) -> None:
        self._set_project(store)
        self.hub.broadcast(self.state_message(), self.state_message)

    def require_store(self) -> Store:
        if self.store is None:
            raise NoProject("No project is open. Create or open one first.")
        return self.store

    def require_library(self) -> Library:
        self.require_store()
        assert self.library is not None
        return self.library

    # Reading

    def state(self) -> dict:
        """Everything a client needs to draw the editor from scratch."""
        store = self.store
        if store is None:
            return {
                "project": None, "timeline": None, "activity": [], "undo": None, "redo": None,
                "media": [], "jobs": self.jobs_summary(), "renders": [],
            }  # fmt: skip
        history = store.history()
        return {
            "project": store.name,
            "timeline": store.timeline().to_json_data(),
            "activity": [_entry(e) for e in history[-ACTIVITY_ON_CONNECT:]],
            **self._undo_redo(store),
            "media": self.media(),
            "jobs": self.jobs_summary(),
            "renders": self.renders(),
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

    # Media

    def media(self) -> list[dict]:
        if self.library is None:
            return []
        used = self._used()
        return [self.media_item(self.library, i, used) for i in self.library.items()]

    def media_item(self, library: Library, item: MediaItem, used: dict[str, list[str]] | None = None) -> dict:
        """An item as clients see it, plus URLs of its prepared files and where it is used."""
        data = item.to_json_data()
        base = f"/media/{library.name}/{item.id}"
        data["files"] = {role: f"{base}/{p.name}" for role, p in library.files(item.id).items()}
        data["used"] = (used if used is not None else self._used()).get(item.id, [])
        return data

    def _used(self) -> dict[str, list[str]]:
        """Timeline IDs (clips and songs) that use each media ID."""
        used: dict[str, list[str]] = {}
        if self.store is None:
            return used
        t = self.store.timeline()
        for c in t.sequence:
            used.setdefault(c.source, []).append(c.id)
        for tr in t.audio.soundtracks:
            for i in tr.items:
                used.setdefault(i.source, []).append(i.id)
        return used

    def jobs_summary(self) -> dict:
        """Media prep in progress. A running export shows in ``rendering``, not as media."""
        current = self.jobs.current
        media = current is not None and self.jobs.current_task != "render"
        return {
            "pending": self.jobs.pending(),
            "current": {"project": current[0], "media": current[1]} if media and current else None,
            "rendering": self.jobs.rendering(),
            "ffmpeg": self.tools is not None,
        }

    async def import_media(self, paths: list[str], recursive: bool) -> dict:
        """Add files and folders to the bin, probe them, and queue their prep."""
        library = self.require_library()
        if self.tools is None:
            raise StoreError("FFmpeg isn't installed or isn't on PATH, so Cutroom can't read media")
        tools = self.tools

        def work() -> tuple[list[MediaItem], list[MediaItem], list[dict]]:
            wanted = [Path(p) for p in paths]
            missing = [{"path": str(p), "reason": "Not found"} for p in wanted if not p.exists()]
            found = scan([p for p in wanted if p.exists()], recursive)
            if len(found) > MAX_IMPORT:
                raise StoreError(f"That is {len(found)} files; import at most {MAX_IMPORT} at a time")
            added, existing = library.add(found)
            with ThreadPoolExecutor(PROBE_THREADS) as pool:
                probed = list(pool.map(lambda i: _probe(tools, library, i), added))
            return probed, existing, missing

        added, existing, skipped = await to_thread.run_sync(work)
        for item in added:
            self.jobs.add(library, item)
        self.hub.broadcast(
            {"type": "media", "project": library.name, "items": [self.media_item(library, i) for i in added], "jobs": self.jobs_summary()},
            self.state_message,
        )  # fmt: skip
        return {
            "added": [self.media_item(library, i) for i in added],
            "alreadyInBin": [i.id for i in existing],
            "skipped": skipped,
        }

    async def retry_media(self, media_id: str) -> dict:
        library = self.require_library()
        item = library.get(media_id)
        if item is None:
            raise StoreError(f"There is no media {media_id!r} in the bin")
        if item.info is None and self.tools is not None:
            item = await to_thread.run_sync(_probe, self.tools, library, item)
        if item.info is not None:
            if item.status != "ready":
                item = library.update(media_id, status="queued", error=None, progress=0.0)
            elif item.analysis.status == "failed":
                item = library.update(media_id, analysis=Analysis())
            self.jobs.add(library, item)
        data = self.media_item(library, item)
        self.hub.broadcast({"type": "media", "project": library.name, "items": [data], "jobs": self.jobs_summary()}, self.state_message)
        return data

    def _job_update(self, library: Library, item: MediaItem) -> None:
        """Called on the job thread; hand the update to the event loop."""
        if self._loop is None or self._loop.is_closed():
            return
        self._loop.call_soon_threadsafe(self._broadcast_media, library, item)

    def _job_analysed(self, library: Library, item: MediaItem) -> None:
        if self._loop is None or self._loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self._refresh_speech(library), self._loop)

    async def _refresh_speech(self, library: Library) -> None:
        """After an analysis lands, update the speech flag of clips already on the timeline."""
        async with self._lock:
            store = self.store
            if store is None or self.library is not library:
                return
            speech = await to_thread.run_sync(library.speech)
            if not commands.mark_speech(store.timeline().model_copy(deep=True), speech):
                return
            changed: list[str] = []

            def change(t: Timeline) -> None:
                changed.extend(commands.mark_speech(t, speech))

            def label() -> str:
                n = len(changed)
                return f"Marked speech in {n} clip{'s' if n != 1 else ''} from the transcript"

            entry = await to_thread.run_sync(lambda: store.apply(change, "app", label))
            self._announce(store, entry)

    # Analysis

    def analysis_of(self, media_id: str, words: bool = False, beats: bool = False) -> dict:
        """What Claude reads about one item: compact text, and the contact sheet's path."""
        library = self.require_library()
        item = library.get(media_id)
        if item is None:
            raise MediaNotFound(f"There is no media {media_id!r} in the bin")
        head = {"id": item.id, "kind": item.kind, "name": item.name}
        state = item.analysis
        data = library.analysis(media_id)
        if data is None:
            message = {
                "waiting": "Waiting for its proxy" if item.status != "ready" else "Waiting in the queue",
                "working": state.step or "Working",
                "failed": state.error or "Analysis failed",
                "off": "Analysis is turned off",
                "ready": "The analysis file is missing",
            }[state.status]
            if item.status in ("failed", "missing"):
                message = item.error or "This file couldn't be prepared"
            return {**head, "status": state.status, "progress": state.progress, "message": message}
        if item.kind == "song":
            return {**head, "status": "ready", **analysis.compact_song(data, beats)}
        out = {**head, "status": "ready", **analysis.compact_video(data, words)}
        sheet = data.get("contactSheet")
        contact = library.file(media_id, "contact")
        if sheet and contact and contact.is_file():
            out["contactSheet"] = {
                "path": str(contact.resolve()),
                "url": f"/media/{library.name}/{item.id}/{contact.name}",
                "columns": sheet["columns"],
                # [seconds, scene] for each numbered frame, left to right, top to bottom.
                "frames": [[f["t"], f["scene"]] for f in sheet["frames"]],
            }
        return out

    def analysis_overview(self) -> list[dict]:
        """A line per item in the bin: enough to choose what to read in full."""
        library = self.require_library()
        out = []
        for item in library.items():
            row: dict = {
                "id": item.id, "kind": item.kind, "name": item.name,
                "duration": item.info.duration if item.info else None, "status": item.analysis.status,
            }  # fmt: skip
            data = library.analysis(item.id) if item.analysis.status == "ready" else None
            if data:
                row.update(analysis.overview(item.kind, data))
            out.append(row)
        return out

    def _broadcast_media(self, library: Library, item: MediaItem) -> None:
        msg = {"type": "media", "project": library.name, "items": [self.media_item(library, item)], "jobs": self.jobs_summary()}
        self.hub.broadcast(msg, self.state_message)

    # Selection

    def set_selection(self, selection: Selection) -> dict:
        self.require_store()
        self._selection = None if selection.empty else selection
        return self.selection()

    def selection(self) -> dict:
        store = self.require_store()
        names = {k: v[2] for k, v in (self.library.facts() if self.library else {}).items()}
        return resolve(self._selection, store.timeline(), names)

    # Frame check

    async def check_frame(self, clip_id: str, at: float | None) -> dict:
        """One full-resolution still of a clip's crop, from the original file."""
        library = self.require_library()
        t = self.timeline()
        clip = t.clip(clip_id)
        if clip is None:
            raise commands.CommandError(f"There is no clip {clip_id!r} on the timeline")
        item = library.get(clip.source)
        if item is None or item.info is None or item.info.display_size is None:
            raise StoreError(f"{clip.source} hasn't been read yet, so there is no frame to pull")
        if self.tools is None:
            raise StoreError("FFmpeg isn't installed or isn't on PATH, so Cutroom can't pull a frame")
        src = Path(item.path)
        if not src.is_file():
            raise StoreError(f"The original of {item.name} isn't at {src} any more")
        seconds = stills.source_time(clip, at)
        folder = library.folder(item.id)
        full = folder / stills.still_name(clip.id, seconds)
        view = folder / stills.still_name(clip.id, seconds, view=True)
        cmd = stills.still_command(self.tools, src, seconds, clip.crop, full, view)

        def work() -> None:
            folder.mkdir(parents=True, exist_ok=True)
            stills.run(cmd)
            stills.prune(folder)

        try:
            await to_thread.run_sync(work)
        except (RuntimeError, OSError, TimeoutError) as exc:
            raise StoreError(f"FFmpeg couldn't pull that frame: {exc}") from exc
        base = f"/media/{library.name}/{item.id}"
        return {
            "clip": clip.id,
            "source": item.id,
            "name": item.name,
            "at": round((seconds - clip.in_) / clip.speed, 3),
            "sourceTime": round(seconds, 3),
            "crop": clip.crop.model_dump(),
            **stills.report(item.info.display_size, clip.crop, t.format),
            "path": str(full.resolve()),
            "url": f"{base}/{full.name}",
            "viewUrl": f"{base}/{view.name}",
        }

    # Exports

    def book(self, root: Path) -> RenderBook:
        book = self._books.get(root)
        if book is None:
            book = self._books[root] = RenderBook(root)
        return book

    def renders(self) -> list[dict]:
        if self.store is None:
            return []
        return [r.to_json_data() for r in self.book(self.store.root).all()]

    async def queue_render(self, by: Who, preset: export.Preset | None) -> dict:
        """Queue the export of the timeline as it is now."""
        library = self.require_library()
        store = self.require_store()
        if self.tools is None:
            raise StoreError("FFmpeg isn't installed or isn't on PATH, so Cutroom can't export")
        t = store.timeline()
        problems = await to_thread.run_sync(renders.check_sources, t, library)
        if problems:
            raise StoreError(" ".join(problems))
        preset = preset or "full"
        rate = export.frame_rate(t.format.fps)
        frames = sum(s.frames for s in export.frame_spans(t, rate))
        w, h = export.output_size(t.format, preset)
        render = self.book(store.root).add(
            version=t.version, preset=preset, by=by, width=w, height=h, fps=round(float(rate), 3),
            duration=round(frames / float(rate), 3), clips=len(t.sequence),
            songs=sum(len(tr.items) for tr in t.audio.soundtracks),
        )  # fmt: skip
        self.jobs.add_render(library, render.id)
        self._broadcast_renders(store.root)
        return render.to_json_data()

    def _render_of(self, render_id: str) -> tuple[RenderBook, Render]:
        store = self.require_store()
        book = self.book(store.root)
        render = book.get(render_id)
        if render is None:
            raise MediaNotFound(f"There is no export {render_id!r}")
        return book, render

    def cancel_render(self, render_id: str) -> dict:
        book, render = self._render_of(render_id)
        if render.status not in ("queued", "working"):
            raise StoreError(f"Export {render_id} has already {'finished' if render.status == 'done' else render.status}")
        self.exporter.request_cancel(book.root, render_id)
        if not self.jobs.cancel_current(book.root, render_id) and render.status == "queued":
            # Not running yet: mark it now; the queue skips it when its turn comes.
            render = book.update(render_id, status="cancelled", step=None, finished_at=renders._now())
            self._broadcast_renders(book.root)
        return render.to_json_data()

    def reveal_render(self, render_id: str) -> dict:
        _, render = self._render_of(render_id)
        if render.status != "done" or not render.path or not Path(render.path).is_file():
            raise StoreError("That export's file isn't there any more")
        renders.reveal(Path(render.path))
        return render.to_json_data()

    def _render_update(self, root: Path, render: Render) -> None:
        """Called on the job thread; hand the update to the event loop."""
        if self._loop is None or self._loop.is_closed():
            return
        self._loop.call_soon_threadsafe(self._broadcast_renders, root)

    def _broadcast_renders(self, root: Path) -> None:
        msg = {
            "type": "renders", "project": root.name,
            "renders": [r.to_json_data() for r in self.book(root).all()], "jobs": self.jobs_summary(),
        }  # fmt: skip
        self.hub.broadcast(msg, self.state_message)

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
        return (await self.run_detailed(cmds, by, label))[0]

    async def run_detailed(
        self, cmds: list[commands.AnyCommand], by: Who, label: str | None = None, project: str | None = None
    ) -> tuple[HistoryEntry, list[str]]:
        """Run commands as one version; also return the IDs they created, in timeline order."""
        async with self._lock:
            store = self._expect(project)
            media = self.library.facts() if self.library else {}
            details: list[str] = []

            speech = self.library.speech() if self.library else {}
            created: list[str] = []

            def change(t: Timeline) -> None:
                before = set(all_ids(t))
                details.extend(commands.run_all(t, cmds, by, media))
                commands.mark_speech(t, speech)
                created[:] = [i for i in all_ids(t) if i not in before]

            entry = await to_thread.run_sync(
                lambda: store.apply(
                    change,
                    by,
                    lambda: commands.summarise(details, label),
                    details if len(cmds) > 1 else None,
                )
            )
            self._announce(store, entry)
            return entry, created

    async def undo(self, by: Who, override: bool = False, project: str | None = None) -> HistoryEntry:
        async with self._lock:
            store = self._expect(project)
            target = store.can_undo()
            if target is not None:
                self._guard(target, by, override, "undo")
            entry = await to_thread.run_sync(store.undo, by)
            self._announce(store, entry)
            return entry

    async def redo(self, by: Who, override: bool = False, project: str | None = None) -> HistoryEntry:
        async with self._lock:
            store = self._expect(project)
            target = store.can_redo()
            if target is not None:
                self._guard(target, by, override, "redo")
            entry = await to_thread.run_sync(store.redo, by)
            self._announce(store, entry)
            return entry

    def _expect(self, project: str | None) -> Store:
        """The open store, refusing an edit meant for another project (someone switched in between)."""
        store = self.require_store()
        if project is not None and project != store.name:
            raise ProjectChanged(
                f"The open project is now '{store.name}', not '{project}': it was switched in the meantime. "
                "Nothing was changed. Read the timeline again (or open the project you meant) before editing."
            )
        return store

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


def _probe(tools: Tools, library: Library, item: MediaItem) -> MediaItem:
    try:
        info = ffmpeg.probe(tools, Path(item.path))
    except (ffmpeg.FFmpegError, ProbeError, OSError, ValueError) as exc:
        return library.update(item.id, status="failed", error=f"FFmpeg can't read this file: {exc}")
    if info.kind != item.kind:
        # A .mp4 with only sound is a song; an audio extension with pictures stays a song too.
        return library.update(item.id, status="failed", error=f"Expected a {item.kind} but found {info.kind} only")
    return library.update(item.id, info=info)


def _entry(e: HistoryEntry) -> dict:
    return e.model_dump(mode="json", exclude_none=True)
