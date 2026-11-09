"""The background queue: one job at a time, FFmpeg at below-normal priority.

Order of work after an import:

1. A thumbnail for every video, read straight from the original (a second or two
   each), so the whole bin has pictures almost at once.
2. Proxies for songs and for videos up to 4K, in import order.
3. Proxies for anything bigger than 4K, since 8K is the slow case.
4. Analysis of each video (transcript, scenes, contact sheet), once every proxy is
   made. Songs are analysed straight after their prep, since beats take seconds.
5. Exports, when everything else is done ("runs when idle"), so ducking uses the
   finished speech analysis. ``renders.Exporter`` does the work.

Analysis runs as its own process (see ``media/analysis.py``). It is on by default;
``CUTROOM_ANALYSIS=off`` turns it off, ``CUTROOM_TRANSCRIBE=off`` skips speech-to-text,
and ``CUTROOM_WHISPER_MODEL`` picks another Whisper model (default ``small``).

Nothing about the queue is saved: on restart, ``resume`` queues every item whose
prepared files are incomplete, because a prepared file only exists once whole.
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .library import Analysis, Library, MediaItem, Prep
from .media import analysis, ffmpeg
from .media.ffmpeg import Cancelled, Encoder, FFmpegError, Runner, Tools

log = logging.getLogger("cutroom.jobs")

Task = Literal["thumb", "prep", "analyse", "render"]
Notify = Callable[[Library, MediaItem], None]
Renderer = Callable[[Library, str, Runner], None]

RENDER_PHASE = 4

LARGE_PIXELS = 4096 * 2304
PROGRESS_INTERVAL = 0.25


@dataclass(order=True)
class Job:
    rank: tuple[int, int]
    library: Library = field(compare=False)
    media_id: str = field(compare=False)
    task: Task = field(compare=False)


def phase(item: MediaItem, task: Task) -> int:
    if task == "thumb":
        return 0
    if task == "analyse":
        return 1 if item.kind == "song" else 3
    info = item.info
    if info and info.width and info.height and info.width * info.height > LARGE_PIXELS:
        return 2
    return 1


QSV_RETRY_PAUSE = 3.0


def analysis_on() -> bool:
    return os.environ.get("CUTROOM_ANALYSIS", "on").lower() != "off"


def transcribe_on() -> bool:
    return os.environ.get("CUTROOM_TRANSCRIBE", "on").lower() != "off"


def whisper_model() -> str:
    return os.environ.get("CUTROOM_WHISPER_MODEL") or analysis.WHISPER_MODEL


def encoders(info_ok_for_qsv: bool) -> list[Encoder]:
    """Encoders to try in order.

    Quick Sync gets a second try before the CPU: on this laptop it occasionally fails
    when the GPU or memory is busy, and the CPU is about six times slower on 8K.
    """
    forced = os.environ.get("CUTROOM_ENCODER")
    if forced in ("qsv", "cpu"):
        return [forced]  # type: ignore[list-item]
    return ["qsv", "qsv", "cpu"] if info_ok_for_qsv else ["cpu"]


def _part(path: Path) -> Path:
    """Temporary name for a file being written; it keeps the extension so FFmpeg picks the format."""
    return path.with_name(f"{path.stem}.part{path.suffix}")


def _finish(part: Path, final: Path) -> None:
    os.replace(part, final)


def _clean(*paths: Path) -> None:
    for p in paths:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


class JobQueue:
    def __init__(
        self, tools: Tools | None, notify: Notify, analysed: Notify | None = None, renderer: Renderer | None = None
    ) -> None:
        self.tools = tools
        self.renderer = renderer
        self.notify = notify
        # Called after an item's analysis is saved (the editor re-marks speech on clips).
        self.analysed = analysed
        self.runner = Runner()
        self._queue: queue.PriorityQueue[Job] = queue.PriorityQueue()
        self._order = itertools.count()
        self._pending: set[tuple[Path, str, Task]] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.current: tuple[str, str] | None = None  # (project, media or render id)
        self.current_task: Task | None = None
        self._current_root: Path | None = None

    # Control

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._work, name="cutroom-jobs", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.runner.cancel()
        self._queue.put(Job((-1, -1), None, "", "prep"))  # type: ignore[arg-type]
        if self._thread:
            self._thread.join(timeout=10)

    def pending(self) -> int:
        """Media items waiting or in work (exports are counted by ``rendering``)."""
        with self._lock:
            return len({(root, mid) for root, mid, task in self._pending if task != "render"})

    def rendering(self) -> int:
        with self._lock:
            return sum(1 for _, _, task in self._pending if task == "render")

    def wait_idle(self, timeout: float = 60) -> bool:
        """Block until the queue is empty (for tests and scripts)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._lock:
                if not self._pending:
                    return True
            time.sleep(0.05)
        return False

    # Queueing

    def add(self, library: Library, item: MediaItem) -> None:
        if item.status in ("failed", "missing") or item.info is None:
            return
        if item.kind == "video" and "thumb" not in library.files(item.id):
            self._put(library, item, "thumb")
        if not library.complete(item.id):
            self._put(library, item, "prep")
        else:
            self._add_analysis(library, item)

    def _add_analysis(self, library: Library, item: MediaItem) -> None:
        if library.analysed(item.id):
            if item.analysis.status != "ready":
                self._set(library, item.id, analysis=item.analysis.model_copy(update={"status": "ready", "step": None, "progress": 1.0}))
            return
        if not analysis_on():
            if item.analysis.status != "off":
                self._set(library, item.id, analysis=Analysis(status="off"))
            return
        if item.analysis.status == "failed":
            return
        if item.analysis.status != "waiting":
            item = self._set(library, item.id, analysis=Analysis())
        self._put(library, item, "analyse")

    def resume(self, library: Library) -> None:
        """Queue whatever an earlier run left unfinished."""
        for item in library.items():
            if library.complete(item.id):
                if item.status != "ready":
                    item = library.update(item.id, status="ready", step=None, progress=1.0, error=None)
                if item.analysis.status == "working":
                    item = library.update(item.id, analysis=Analysis())
                self._add_analysis(library, item)
                continue
            if item.status == "failed" or item.info is None:
                continue
            if not Path(item.path).is_file():
                library.update(item.id, status="missing", step=None, error="The original file has moved or been deleted")
                continue
            if item.status != "queued":
                item = library.update(item.id, status="queued", step=None, progress=0.0)
            self.add(library, item)

    def _put(self, library: Library, item: MediaItem, task: Task) -> None:
        self._put_id(library, item.id, task, phase(item, task))

    def _put_id(self, library: Library, job_id: str, task: Task, rank: int) -> None:
        key = (library.root, job_id, task)
        with self._lock:
            if key in self._pending:
                return
            self._pending.add(key)
        self._queue.put(Job((rank, next(self._order)), library, job_id, task))

    def add_render(self, library: Library, render_id: str) -> None:
        """Queue an export; it runs once nothing else is waiting."""
        self._put_id(library, render_id, "render", RENDER_PHASE)

    def cancel_current(self, root: Path, job_id: str) -> bool:
        """Stop the running job if it is ``job_id`` of the project at ``root``."""
        with self._lock:
            if self._current_root == root and self.current is not None and self.current[1] == job_id:
                self.runner.cancel()
                return True
            return False

    # Working

    def _work(self) -> None:
        while not self._stop.is_set():
            job = self._queue.get()
            if self._stop.is_set():
                break
            with self._lock:
                self.current = (job.library.name, job.media_id)
                self.current_task, self._current_root = job.task, job.library.root
                self.runner.reset()
            try:
                if job.task == "render":
                    if self.renderer:
                        self.renderer(job.library, job.media_id, self.runner)
                elif job.task == "thumb":
                    self._thumb(job.library, job.media_id)
                elif job.task == "analyse":
                    self._analyse(job.library, job.media_id)
                else:
                    self._prep(job.library, job.media_id)
            except Exception:  # noqa: BLE001 - one bad file must not stop the queue
                log.exception("Job failed: %s %s", job.media_id, job.task)
            finally:
                with self._lock:
                    self.current = None
                    self.current_task = self._current_root = None
                    self._pending.discard((job.library.root, job.media_id, job.task))

    def _set(self, library: Library, media_id: str, save: bool = True, **fields: object) -> MediaItem:
        item = library.update(media_id, save=save, **fields)
        self.notify(library, item)
        return item

    def _thumb(self, library: Library, media_id: str) -> None:
        item = library.get(media_id)
        if item is None or item.info is None or self.tools is None:
            return
        dst = library.file(media_id, "thumb")
        assert dst is not None
        dst.parent.mkdir(parents=True, exist_ok=True)
        part = _part(dst)
        try:
            at = min(item.info.duration / 3, max(0.0, item.info.duration - 0.1))
            # A rotated clip's embedded preview is stored sideways; decoding a keyframe turns it upright.
            preview = item.info.preview_stream if item.info.rotation == 0 else None
            self.runner.run(ffmpeg.thumbnail_command(self.tools, Path(item.path), part, at, preview))
            _finish(part, dst)
            self.notify(library, library.get(media_id))  # type: ignore[arg-type]
        except (FFmpegError, Cancelled, OSError) as exc:
            # Not fatal: prep makes the thumbnail from the proxy instead.
            log.info("Thumbnail from original failed for %s: %s", media_id, exc)
            _clean(part)

    def _prep(self, library: Library, media_id: str) -> None:
        item = library.get(media_id)
        if item is None or item.info is None:
            return
        if self.tools is None:
            self._set(library, media_id, status="failed", step=None, error="FFmpeg isn't installed or isn't on PATH")
            return
        if not Path(item.path).is_file():
            self._set(library, media_id, status="missing", step=None, error="The original file has moved or been deleted")
            return
        library.folder(media_id).mkdir(parents=True, exist_ok=True)
        self._set(library, media_id, status="working", step="Starting", progress=0.0, error=None)
        try:
            if item.kind == "video":
                self._prep_video(library, item)
            else:
                self._prep_song(library, item)
        except Cancelled:
            self._set(library, media_id, status="queued", step=None, progress=0.0)
            return
        except (FFmpegError, OSError, ValueError) as exc:
            self._set(library, media_id, status="failed", step=None, progress=0.0, error=str(exc))
            return
        item = self._set(library, media_id, status="ready", step=None, progress=1.0, error=None)
        self._add_analysis(library, item)

    def _progress(self, library: Library, media_id: str, step: str, start: float, span: float):
        last = [0.0]

        def report(fraction: float) -> None:
            now = time.monotonic()
            if now - last[0] >= PROGRESS_INTERVAL:
                last[0] = now
                self._set(library, media_id, save=False, step=step, progress=round(start + span * fraction, 3))

        return report

    def _prep_video(self, library: Library, item: MediaItem) -> None:
        assert self.tools is not None and item.info is not None
        info, src = item.info, Path(item.path)
        files = {role: library.file(item.id, role) for role in ("proxy", "speech", "thumb", "filmstrip", "peaks")}
        proxy, speech = files["proxy"], files["speech"]
        assert proxy and speech

        if not proxy.is_file():
            self._set(library, item.id, step="Making proxy")
            report = self._progress(library, item.id, "Making proxy", 0.0, 0.85)
            last_error: Exception | None = None
            qsv_error: str | None = None
            for encoder in encoders(ffmpeg.qsv_usable(info)):
                if encoder == "qsv" and last_error is not None:
                    time.sleep(QSV_RETRY_PAUSE)
                p_part, s_part = _part(proxy), _part(speech)
                started = time.monotonic()
                try:
                    cmd = ffmpeg.proxy_command(self.tools, src, p_part, s_part, info, encoder)
                    self.runner.run(cmd, info.duration, report)
                except FFmpegError as exc:
                    log.warning("Proxy with %s failed for %s: %s", encoder, item.id, exc)
                    last_error = exc
                    if encoder == "qsv":
                        qsv_error = str(exc)
                    _clean(p_part, s_part)
                    continue
                except Cancelled:
                    _clean(p_part, s_part)
                    raise
                elapsed = time.monotonic() - started
                _finish(p_part, proxy)
                if s_part.is_file():
                    _finish(s_part, speech)
                note = f"Quick Sync failed ({qsv_error}), so the CPU made this proxy" if encoder == "cpu" and qsv_error else None
                prep = Prep(
                    encoder=encoder, seconds=round(elapsed, 2), speed=round(info.duration / elapsed, 2), note=note
                )
                self._set(library, item.id, prep=prep)
                break
            else:
                raise FFmpegError(f"Couldn't make a proxy: {last_error}")

        thumb = files["thumb"]
        assert thumb
        if not thumb.is_file():
            part = _part(thumb)
            self.runner.run(ffmpeg.thumbnail_command(self.tools, proxy, part, info.duration / 3))
            _finish(part, thumb)

        filmstrip = files["filmstrip"]
        assert filmstrip
        if not filmstrip.is_file():
            self._set(library, item.id, save=False, step="Making filmstrip", progress=0.88)
            frames = ffmpeg.filmstrip_frames(info.duration)
            part = _part(filmstrip)
            self.runner.run(ffmpeg.filmstrip_command(self.tools, proxy, part, info, frames))
            _finish(part, filmstrip)
            self._set(library, item.id, filmstrip_frames=frames)

        peaks = files["peaks"]
        assert peaks
        if info.has_audio and not peaks.is_file():
            self._set(library, item.id, save=False, step="Drawing waveform", progress=0.95)
            self._write_peaks(proxy, peaks)

    def _prep_song(self, library: Library, item: MediaItem) -> None:
        assert self.tools is not None and item.info is not None
        audio, peaks = library.file(item.id, "audio"), library.file(item.id, "peaks")
        assert audio and peaks
        if not audio.is_file():
            report = self._progress(library, item.id, "Making preview audio", 0.0, 0.8)
            self._set(library, item.id, step="Making preview audio")
            part = _part(audio)
            started = time.monotonic()
            try:
                self.runner.run(ffmpeg.song_command(self.tools, Path(item.path), part), item.info.duration, report)
            except (FFmpegError, Cancelled):
                _clean(part)
                raise
            elapsed = time.monotonic() - started
            _finish(part, audio)
            self._set(
                library, item.id,
                prep=Prep(encoder="aac", seconds=round(elapsed, 2), speed=round(item.info.duration / elapsed, 2)),
            )  # fmt: skip
        if not peaks.is_file():
            self._set(library, item.id, save=False, step="Drawing waveform", progress=0.9)
            self._write_peaks(audio, peaks)

    def _analyse(self, library: Library, media_id: str) -> None:
        item = library.get(media_id)
        if item is None or item.info is None or self.tools is None or not library.complete(media_id):
            return
        out = library.folder(media_id)
        if item.kind == "video":
            speech = library.file(media_id, "speech")
            cmd = analysis.command(
                "video", out, self.tools.ffmpeg, proxy=library.file(media_id, "proxy"),
                speech=speech if speech and speech.is_file() else None,
                duration=item.info.duration, transcribe=transcribe_on(), model=whisper_model(),
            )  # fmt: skip
        else:
            cmd = analysis.command("song", out, self.tools.ffmpeg, audio=library.file(media_id, "audio"), duration=item.info.duration)

        state = Analysis(status="working", step="Starting")
        self._set(library, media_id, analysis=state)
        last = [0.0]

        def on_line(line: str) -> None:
            parsed = analysis.parse_progress(line)
            if parsed is None:
                return
            fraction, step = parsed
            now = time.monotonic()
            if now - last[0] >= PROGRESS_INTERVAL or step != state.step:
                last[0] = now
                state.progress, state.step = round(fraction, 3), step
                self._set(library, media_id, save=False, analysis=state.model_copy())

        started = time.monotonic()
        try:
            self.runner.run(cmd, on_line=on_line)
        except Cancelled:
            self._set(library, media_id, analysis=Analysis())
            return
        except (FFmpegError, OSError) as exc:
            log.warning("Analysis failed for %s: %s", media_id, exc)
            self._set(library, media_id, analysis=Analysis(status="failed", error=str(exc)))
            return
        data = library.analysis(media_id) or {}
        done = Analysis(
            status="ready", progress=1.0, seconds=round(time.monotonic() - started, 2),
            speech=data.get("speech") if item.kind == "video" else None,
        )  # fmt: skip
        item = self._set(library, media_id, analysis=done)
        if self.analysed:
            self.analysed(library, item)

    def _write_peaks(self, src: Path, dst: Path) -> None:
        assert self.tools is not None
        pcm = self.runner.output(ffmpeg.pcm_command(self.tools, src))
        data = {"perSecond": ffmpeg.PEAKS_PER_SECOND, "peaks": ffmpeg.peaks_from_pcm(pcm)}
        part = _part(dst)
        part.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        _finish(part, dst)
