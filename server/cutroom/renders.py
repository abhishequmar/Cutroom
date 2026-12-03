"""Exports: the render list of a project (`renders.json`) and the work of making one.

A render is queued with the timeline version it exports, so edits made while it
waits or runs don't change it. It runs on the job queue like media prep (one job
at a time, FFmpeg at below-normal priority), after anything already queued.

Files: segments go to ``exports/.work/<id>/`` and are deleted when the export is
done; the finished film is written as ``*.part.mp4`` and renamed, so a file in
``exports/`` is always whole. If Cutroom stops mid-render, the render is queued
again on the next start.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from fractions import Fraction
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import Field

from . import notify
from .library import Library
from .media import export
from .media.export import Preset, Source
from .media.ffmpeg import Cancelled, Encoder, FFmpegError, Runner, Tools
from .models import Model, Timeline, Who
from .store import VERSIONS_DIR, StoreError, write_atomic

log = logging.getLogger("cutroom.renders")

RENDERS_FILE = "renders.json"
EXPORTS_DIR = "exports"
WORK_DIR = ".work"
KEEP_RENDERS = 30
# Share of the progress bar for the final join and mix; segments get the rest.
FINAL_SHARE = 0.08
QSV_RETRY_PAUSE = 3.0

RenderStatus = Literal["queued", "working", "done", "failed", "cancelled"]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class Render(Model):
    id: str
    version: int
    preset: Preset = "full"
    by: Who
    status: RenderStatus = "queued"
    step: str | None = None
    progress: float = Field(0.0, ge=0, le=1)
    width: int
    height: int
    fps: float
    duration: float
    clips: int
    songs: int
    name: str | None = None
    path: str | None = None
    size: int | None = None
    encoder: str | None = None
    note: str | None = None
    error: str | None = None
    queued_at: str = Field(default_factory=_now)
    started_at: str | None = None
    finished_at: str | None = None
    # Seconds of work, and seconds of film per second of work.
    seconds: float | None = None
    speed: float | None = None

    def to_json_data(self) -> dict:
        return self.model_dump(mode="json", by_alias=True)


class RenderBook:
    """The single writer of one project's `renders.json`. Safe to call from several threads."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.RLock()
        self._renders: dict[str, Render] = {}
        path = root / RENDERS_FILE
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            for d in data.get("renders", []):
                r = Render.model_validate(d)
                self._renders[r.id] = r

    @property
    def exports(self) -> Path:
        return self.root / EXPORTS_DIR

    def work(self, render_id: str) -> Path:
        return self.exports / WORK_DIR / render_id

    def _save(self) -> None:
        data = {"renders": [r.to_json_data() for r in self._renders.values()]}
        write_atomic(self.root / RENDERS_FILE, json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    def all(self) -> list[Render]:
        """Newest first."""
        with self._lock:
            return sorted((r.model_copy() for r in self._renders.values()), key=lambda r: -int(r.id[1:]))

    def get(self, render_id: str) -> Render | None:
        with self._lock:
            r = self._renders.get(render_id)
            return r.model_copy() if r else None

    def add(self, **fields: object) -> Render:
        with self._lock:
            n = max((int(i[1:]) for i in self._renders), default=0) + 1
            render = Render(id=f"r{n}", **fields)  # type: ignore[arg-type]
            self._renders[render.id] = render
            self._prune()
            self._save()
            return render.model_copy()

    def update(self, render_id: str, save: bool = True, **fields: object) -> Render:
        with self._lock:
            r = Render.model_validate({**self._renders[render_id].model_dump(), **fields})
            self._renders[render_id] = r
            if save:
                self._save()
            return r.model_copy()

    def unfinished(self) -> list[Render]:
        with self._lock:
            return [r.model_copy() for r in sorted(self._renders.values(), key=lambda r: int(r.id[1:]))
                    if r.status in ("queued", "working")]  # fmt: skip

    def _prune(self) -> None:
        """Forget the oldest finished renders (their files stay in exports/)."""
        done = sorted((r for r in self._renders.values() if r.status not in ("queued", "working")), key=lambda r: int(r.id[1:]))
        for r in done[: max(0, len(self._renders) - KEEP_RENDERS)]:
            del self._renders[r.id]


def export_name(project: str, version: int, size: tuple[int, int], folder: Path) -> str:
    """``trip-v12-3840x2160.mp4``, with ``-2``, ``-3``… if that name is taken."""
    base = f"{project}-v{version}-{size[0]}x{size[1]}"
    name, n = f"{base}.mp4", 2
    while (folder / name).exists():
        name, n = f"{base}-{n}.mp4", n + 1
    return name


def read_version(root: Path, version: int) -> Timeline:
    """The timeline as it was at ``version`` (read-only; the editor's store stays the only writer)."""
    path = root / VERSIONS_DIR / f"{version:06d}.json"
    if not path.is_file():
        raise StoreError(f"Version {version} of the timeline is missing, so it can't be exported")
    return Timeline.model_validate_json(path.read_text(encoding="utf-8"))


def check_sources(timeline: Timeline, library: Library) -> list[str]:
    """Why the timeline can't be exported, as plain sentences (empty when it can)."""
    problems: list[str] = []
    if not timeline.sequence:
        return ["There are no clips on the timeline to export."]
    needed = [c.source for c in timeline.sequence] + [i.source for t in timeline.audio.soundtracks for i in t.items]
    for media_id in dict.fromkeys(needed):
        item = library.get(media_id)
        if item is None:
            problems.append(f"{media_id} isn't in the bin any more.")
        elif item.info is None:
            problems.append(f"{item.name} hasn't been read yet.")
        elif not Path(item.path).is_file():
            problems.append(f"The original of {item.name} isn't at {item.path} any more.")
    return problems


Notify = Callable[[Path, Render], None]


class Exporter:
    """Makes renders. ``notify`` is called (on the job thread) after every change to one."""

    def __init__(self, tools: Tools | None, notify: Notify, books: Callable[[Path], RenderBook]) -> None:
        self.tools = tools
        self.notify = notify
        self.books = books
        self._cancel: set[tuple[Path, str]] = set()
        self._lock = threading.Lock()

    def request_cancel(self, root: Path, render_id: str) -> None:
        with self._lock:
            self._cancel.add((root, render_id))

    def _cancel_requested(self, root: Path, render_id: str) -> bool:
        with self._lock:
            return (root, render_id) in self._cancel

    def _set(self, book: RenderBook, render_id: str, save: bool = True, **fields: object) -> Render:
        r = book.update(render_id, save=save, **fields)
        self.notify(book.root, r)
        return r

    def run(self, library: Library, render_id: str, runner: Runner) -> None:
        """The job: render ``render_id`` of ``library``'s project. Never raises for a bad render."""
        book = self.books(library.root)
        render = book.get(render_id)
        if render is None or render.status not in ("queued", "working"):
            return
        if self._cancel_requested(library.root, render_id):
            self._finish_cancel(book, render_id)
            return
        started = time.monotonic()
        self._set(book, render_id, status="working", step="Starting", progress=0.0, error=None, started_at=_now())
        work = book.work(render_id)
        try:
            if self.tools is None:
                raise FFmpegError("FFmpeg isn't installed or isn't on PATH")
            self._render(library, book, render, runner, work)
        except Cancelled:
            if self._cancel_requested(library.root, render_id):
                self._finish_cancel(book, render_id)
            else:  # Cutroom is stopping: run it again next time.
                self._set(book, render_id, status="queued", step=None, progress=0.0)
            return
        except (FFmpegError, StoreError, OSError, ValueError) as exc:
            log.warning("Render %s failed: %s", render_id, exc)
            self._set(book, render_id, status="failed", step=None, error=str(exc), finished_at=_now())
            notify.toast("Export failed", f"{library.name}: {exc}")
            return
        except Exception as exc:  # noqa: BLE001 - a bug must not leave the render "working" forever
            log.exception("Render %s failed", render_id)
            self._set(book, render_id, status="failed", step=None, error=f"Export stopped unexpectedly: {exc}", finished_at=_now())
            return
        finally:
            shutil.rmtree(work, ignore_errors=True)
        elapsed = time.monotonic() - started
        r = book.get(render_id)
        assert r is not None
        r = self._set(
            book, render_id, status="done", step=None, progress=1.0, finished_at=_now(),
            seconds=round(elapsed, 1), speed=round(r.duration / elapsed, 2) if elapsed > 0 else None,
        )  # fmt: skip
        notify.toast("Export finished", f"{r.name} · {r.width}×{r.height} · {_length(r.duration)}", r.path)

    def _finish_cancel(self, book: RenderBook, render_id: str) -> None:
        with self._lock:
            self._cancel.discard((book.root, render_id))
        self._set(book, render_id, status="cancelled", step=None, finished_at=_now())

    def _render(self, library: Library, book: RenderBook, render: Render, runner: Runner, work: Path) -> None:
        assert self.tools is not None
        tools = self.tools
        timeline = read_version(library.root, render.version)
        problems = check_sources(timeline, library)
        if problems:
            raise StoreError(" ".join(problems))

        rate = export.frame_rate(timeline.format.fps)
        size = (render.width, render.height)
        spans = export.frame_spans(timeline, rate)
        total_frames = sum(s.frames for s in spans)
        sources: dict[str, Source] = {}
        for c in timeline.sequence:
            item = library.get(c.source)
            assert item and item.info
            sources[c.source] = Source(Path(item.path), item.info)

        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        book.exports.mkdir(parents=True, exist_ok=True)

        forced = os.environ.get("CUTROOM_ENCODER")
        qsv_ok = forced != "cpu" and all(export.qsv_usable(s.info) for s in sources.values())
        encoder: Encoder = "qsv" if qsv_ok else "cpu"
        note: str | None = None
        weights = [s.frames / total_frames * (1 - FINAL_SHARE) for s in spans]

        while True:
            try:
                outpoints = self._segments(timeline, spans, sources, rate, size, encoder, work, runner, book, render.id, weights)
                break
            except FFmpegError as exc:
                if encoder == "cpu" or forced == "qsv":
                    raise
                # Every segment must come from the same encoder to join without re-encoding,
                # so a Quick Sync failure starts the export again on the CPU.
                log.warning("Quick Sync export failed for %s, using the CPU: %s", render.id, exc)
                note = f"Quick Sync failed ({exc}), so the CPU made this export"
                encoder = "cpu"
        self._set(book, render.id, encoder=encoder, note=note)

        # Join and mix.
        self._set(book, render.id, save=False, step="Mixing sound and joining", progress=round(1 - FINAL_SHARE, 3))
        n = len(spans)
        videos = [work / f"seg{i:04d}.mp4" for i in range(n)]
        audios = [work / f"seg{i:04d}.wav" for i in range(n)]
        (work / "video.txt").write_text(export.concat_list(videos), encoding="utf-8")
        (work / "audio.txt").write_text(export.concat_list(audios, outpoints), encoding="utf-8")
        seconds = sum(
            (op if op is not None else s.seconds(rate)) for s, op in zip(spans, outpoints)
        )
        song_paths: dict[str, Path] = {}
        for t in timeline.audio.soundtracks:
            for i in t.items:
                item = library.get(i.source)
                if item is not None:
                    song_paths[i.source] = Path(item.path)
        songs = export.audible_songs(timeline, seconds, song_paths)
        speech = export.speech_on_timeline(timeline, library.speech().get)
        graph = work / "mix.txt"
        graph.write_text(export.mix_graph(timeline, songs, seconds, speech), encoding="utf-8")

        name = export_name(library.name, render.version, size, book.exports)
        final = book.exports / name
        part = final.with_name(f"{final.stem}.part.mp4")
        report = self._progress(book, render.id, "Mixing sound and joining", 1 - FINAL_SHARE, FINAL_SHARE)
        try:
            runner.run(export.final_command(tools, work / "video.txt", work / "audio.txt", graph, songs, seconds, part), seconds, report)
            os.replace(part, final)
        finally:
            part.unlink(missing_ok=True)
        self._set(book, render.id, name=name, path=str(final.resolve()), size=final.stat().st_size, duration=round(seconds, 3))

    def _segments(
        self,
        timeline: Timeline,
        spans: list[export.Span],
        sources: dict[str, Source],
        rate: Fraction,
        size: tuple[int, int],
        encoder: Encoder,
        work: Path,
        runner: Runner,
        book: RenderBook,
        render_id: str,
        weights: list[float],
    ) -> list[float | None]:
        """Encode every clip. Returns, per segment, where to cut its sound if the video came out short."""
        assert self.tools is not None
        outpoints: list[float | None] = []
        done = 0.0
        n = len(spans)
        for i, (clip, span) in enumerate(zip(timeline.sequence, spans)):
            step = f"Clip {i + 1} of {n}"
            video, audio = work / f"seg{i:04d}.mp4", work / f"seg{i:04d}.wav"
            src = sources[clip.source]
            attempts: list[Encoder] = [encoder, encoder] if encoder == "qsv" else [encoder]
            for attempt, enc in enumerate(attempts):
                if attempt:
                    time.sleep(QSV_RETRY_PAUSE)
                self._set(book, render_id, save=False, step=step, progress=round(done, 3))
                counter = FrameCounter(span.frames, lambda f, d=done, w=weights[i]: self._tick(book, render_id, step, d + w * f))
                cmd = export.segment_command(
                    self.tools, src, clip.in_, clip.crop, span.frames, rate, size, enc, video, audio, clip.speed
                )
                try:
                    runner.run(cmd, on_line=counter.line)
                    break
                except FFmpegError:
                    video.unlink(missing_ok=True)
                    audio.unlink(missing_ok=True)
                    if attempt == len(attempts) - 1:
                        raise
            made = counter.frames
            # A clip that runs to the very end of its file can come out a frame short;
            # its sound is cut to match so nothing after it slips.
            outpoints.append(made / float(rate) if 0 < made < span.frames else None)
            done += weights[i]
        return outpoints

    def _progress(self, book: RenderBook, render_id: str, step: str, start: float, span: float):
        def report(fraction: float) -> None:
            self._tick(book, render_id, step, start + span * fraction)

        return report

    _last_tick: float = 0.0

    def _tick(self, book: RenderBook, render_id: str, step: str, progress: float) -> None:
        now = time.monotonic()
        if now - self._last_tick >= 0.25:
            self._last_tick = now
            self._set(book, render_id, save=False, step=step, progress=round(min(1.0, progress), 3))


class FrameCounter:
    """Reads ``-progress`` lines: frames written so far, as a fraction of ``total``."""

    def __init__(self, total: int, report: Callable[[float], None]) -> None:
        self.total = total
        self.report = report
        self.frames = 0

    def line(self, line: str) -> None:
        if line.startswith("frame="):
            try:
                self.frames = int(line.split("=", 1)[1])
            except ValueError:
                return
            self.report(min(1.0, self.frames / max(1, self.total)))


def _length(seconds: float) -> str:
    m, s = divmod(int(round(seconds)), 60)
    return f"{m}:{s:02d}"


def reveal(path: Path) -> None:
    """Show the file selected in Explorer (or its folder elsewhere)."""
    if os.name == "nt":
        subprocess.Popen(["explorer.exe", f"/select,{path}"], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:  # pragma: no cover - this app targets Windows
        opener = shutil.which("xdg-open") or shutil.which("open")
        if opener:
            subprocess.Popen([opener, str(path.parent)])
