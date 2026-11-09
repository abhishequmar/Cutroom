"""FFmpeg commands for media prep, and a runner that reports progress.

Command builders are pure functions returning argument lists, so they are
testable without FFmpeg. ``run`` starts FFmpeg at below-normal priority.

Proxies are 960×540 (or smaller, keeping the shape) H.264 with a keyframe every
12 frames so scrubbing is instant. On this laptop's Intel UHD 620, Quick Sync
decodes, scales and encodes entirely on the GPU, but only through a DXVA2 child
device: the D3D11 route fails to create its textures. Rotated footage is turned
upright in the proxy, so the proxy, its thumbnails and crops all share one
orientation: the one you see. Anything Quick Sync can't handle falls back to
libx264 on the CPU. Speeds are in docs/benchmarks.md.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .probe import PROBE_ARGS, MediaInfo, parse_probe

Encoder = Literal["qsv", "cpu"]

PROXY_BOX = (960, 540)
GOP = 12
PROXY_VIDEO_BITRATE = "2M"
PROXY_AUDIO_BITRATE = "128k"
SONG_AUDIO_BITRATE = "192k"
THUMB_WIDTH = 320
FILMSTRIP_HEIGHT = 90
SPEECH_RATE = 16000
PEAK_RATE = 8000  # Hz of the mono PCM that waveform peaks are measured from
PEAKS_PER_SECOND = 50

_BELOW_NORMAL = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class FFmpegError(RuntimeError):
    pass


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class Tools:
    ffmpeg: str
    ffprobe: str


def find_tools() -> Tools | None:
    """FFmpeg from CUTROOM_FFMPEG_DIR, or from PATH."""
    folder = os.environ.get("CUTROOM_FFMPEG_DIR")
    if folder:
        ff, fp = Path(folder) / "ffmpeg", Path(folder) / "ffprobe"
        found = shutil.which(str(ff)), shutil.which(str(fp))
    else:
        found = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if found[0] and found[1]:
        return Tools(found[0], found[1])
    return None


# Sizes


def _even(n: float) -> int:
    return max(2, int(round(n / 2)) * 2)


def fit(width: int, height: int, box: tuple[int, int]) -> tuple[int, int]:
    """Largest even size with the same shape that fits ``box`` (swapped for portrait)."""
    bw, bh = box if width >= height else (box[1], box[0])
    scale = min(bw / width, bh / height, 1.0)
    return _even(width * scale), _even(height * scale)


def proxy_size(info: MediaInfo) -> tuple[int, int]:
    size = info.display_size or PROXY_BOX
    return fit(size[0], size[1], PROXY_BOX)


def filmstrip_frames(duration: float) -> int:
    """One frame every two seconds, between 8 and 120 frames."""
    return max(8, min(120, round(duration / 2)))


# Commands


def probe_command(tools: Tools, src: Path) -> list[str]:
    return [tools.ffprobe, *PROBE_ARGS, str(src)]


def _base(tools: Tools) -> list[str]:
    return [tools.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]


def _progress() -> list[str]:
    return ["-progress", "pipe:1", "-nostats"]


def qsv_usable(info: MediaInfo) -> bool:
    """Quick Sync handles H.264/HEVC up to 8K, at any quarter-turn rotation."""
    return info.video_codec in ("h264", "hevc") and info.rotation in (0, 90, 180, 270)


# FFmpeg filters that turn a frame by ``rotation`` degrees clockwise.
ROTATE_FILTERS = {90: "transpose=clock", 180: "hflip,vflip", 270: "transpose=cclock"}


def proxy_command(
    tools: Tools, src: Path, dst: Path, speech: Path | None, info: MediaInfo, encoder: Encoder
) -> list[str]:
    """The proxy MP4, plus a 16 kHz mono WAV for speech-to-text when the clip has sound."""
    w, h = proxy_size(info)
    if encoder == "qsv":
        if info.rotation:
            # Quick Sync's own rotation is unreliable on this GPU, so it only decodes and
            # scales (in the file's stored orientation); FFmpeg's transpose then turns the
            # small frame on the CPU, which costs little at 540p. The input's rotation flag
            # is cleared so the proxy isn't turned twice by players.
            stored = (h, w) if info.rotation % 180 else (w, h)
            rotate = ["-display_rotation:v:0", "0"]
            vf = f"vpp_qsv=w={stored[0]}:h={stored[1]}:format=nv12,hwdownload,format=nv12,{ROTATE_FILTERS[info.rotation]}"
        else:
            rotate = []
            vf = f"vpp_qsv=w={w}:h={h}:format=nv12"
        video = [
            *rotate,
            "-init_hw_device", "qsv=qs:hw_any,child_device_type=dxva2",
            "-hwaccel", "qsv", "-hwaccel_device", "qs", "-hwaccel_output_format", "qsv",
            "-i", str(src),
            "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", vf,
            "-c:v", "h264_qsv", "-preset", "veryfast", "-b:v", PROXY_VIDEO_BITRATE,
            "-g", str(GOP), "-bf", "0",
        ]  # fmt: skip
    else:
        video = [
            "-i", str(src),
            "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", f"scale={w}:{h}:flags=bilinear,format=yuv420p",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-g", str(GOP), "-keyint_min", str(GOP), "-sc_threshold", "0",
            "-threads", "3",
        ]  # fmt: skip
    cmd = [
        *_base(tools), *_progress(),
        *video,
        "-c:a", "aac", "-b:a", PROXY_AUDIO_BITRATE, "-ac", "2",
        "-map_metadata", "-1", "-dn", "-sn", "-write_tmcd", "0",
        "-movflags", "+faststart", "-f", "mp4", str(dst),
    ]  # fmt: skip
    if speech is not None and info.has_audio:
        cmd += ["-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(SPEECH_RATE), "-c:a", "pcm_s16le", "-f", "wav", str(speech)]
    return cmd


def song_command(tools: Tools, src: Path, dst: Path) -> list[str]:
    """An AAC copy of a song that every browser plays and seeks."""
    return [
        *_base(tools), *_progress(),
        "-i", str(src), "-map", "0:a:0", "-vn",
        "-c:a", "aac", "-b:a", SONG_AUDIO_BITRATE, "-ac", "2",
        "-map_metadata", "-1", "-movflags", "+faststart", "-f", "mp4", str(dst),
    ]  # fmt: skip


def thumbnail_command(
    tools: Tools, src: Path, dst: Path, at: float, preview_stream: int | None = None
) -> list[str]:
    """One small picture for the bin.

    An embedded preview (DJI clips carry a 1280×720 frame) takes about 0.2 s. Otherwise
    only keyframes are decoded near ``at``: about 2.5 s on an 8K original, against 7.5 s
    for decoding up to the exact frame.
    """
    if preview_stream is not None:
        pick = ["-i", str(src), "-map", f"0:{preview_stream}"]
    else:
        pick = ["-skip_frame", "nokey", "-ss", f"{at:.3f}", "-i", str(src), "-map", "0:v:0"]
    return [
        *_base(tools), *pick, "-frames:v", "1",
        "-vf", f"scale={THUMB_WIDTH}:-2:flags=bilinear", "-q:v", "4", "-f", "image2", str(dst),
    ]  # fmt: skip


def filmstrip_command(tools: Tools, proxy: Path, dst: Path, info: MediaInfo, frames: int) -> list[str]:
    """Evenly spaced frames from the proxy in one horizontal strip."""
    w, h = proxy_size(info)
    tile_w = _even(FILMSTRIP_HEIGHT * w / h)
    rate = f"{frames}/{info.duration:.3f}"
    return [
        *_base(tools),
        "-i", str(proxy), "-map", "0:v:0",
        "-vf", f"fps={rate},scale={tile_w}:{FILMSTRIP_HEIGHT}:flags=bilinear,tile={frames}x1",
        "-frames:v", "1", "-q:v", "5", "-f", "image2", str(dst),
    ]  # fmt: skip


def pcm_command(tools: Tools, src: Path) -> list[str]:
    """Mono 8 kHz 16-bit PCM on stdout, for measuring waveform peaks."""
    return [
        *_base(tools),
        "-i", str(src), "-map", "0:a:0", "-vn",
        "-ac", "1", "-ar", str(PEAK_RATE), "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1",
    ]  # fmt: skip


# Waveforms


def peaks_from_pcm(pcm: bytes, rate: int = PEAK_RATE, per_second: int = PEAKS_PER_SECOND) -> list[int]:
    """Loudest sample in each window, scaled 0–255."""
    import array

    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if sys.byteorder == "big":
        samples.byteswap()
    step = max(1, rate // per_second)
    peaks = []
    for i in range(0, len(samples), step):
        window = samples[i : i + step]
        loudest = max(max(window), -min(window))
        peaks.append(min(255, loudest * 255 // 32767))
    return peaks


# Running


def _popen(cmd: list[str], **kw: object) -> subprocess.Popen:
    if os.name == "nt":
        return subprocess.Popen(cmd, creationflags=_BELOW_NORMAL | _NO_WINDOW, **kw)  # type: ignore[call-overload]
    return subprocess.Popen(cmd, preexec_fn=lambda: os.nice(10), **kw)  # type: ignore[call-overload]


def probe(tools: Tools, src: Path) -> MediaInfo:
    res = subprocess.run(
        probe_command(tools, src), capture_output=True, text=True, timeout=60,
        creationflags=_NO_WINDOW if os.name == "nt" else 0,
    )  # fmt: skip
    if res.returncode != 0:
        raise FFmpegError(_last_line(res.stderr) or "FFmpeg can't read this file")
    return parse_probe(json.loads(res.stdout))


def _last_line(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[-1][:300] if lines else ""


class Runner:
    """Runs one FFmpeg process at a time and can stop it from another thread."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._cancelled = threading.Event()
        self._lock = threading.Lock()

    def cancel(self) -> None:
        self._cancelled.set()
        with self._lock:
            if self._proc and self._proc.poll() is None:
                self._proc.kill()

    def reset(self) -> None:
        self._cancelled.clear()

    def run(
        self,
        cmd: list[str],
        duration: float | None = None,
        on_progress: Callable[[float], None] | None = None,
        on_line: Callable[[str], None] | None = None,
    ) -> None:
        """Run ``cmd``; ``on_progress`` gets 0–1 when the command reports ``-progress pipe:1``.

        ``on_line`` gets every line of output instead, for processes with their own
        progress format (the analysis process).
        """
        if self._cancelled.is_set():
            raise Cancelled
        with self._lock:
            self._proc = proc = _popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace",
            )  # fmt: skip
        # Drain stderr on its own thread so a chatty FFmpeg can't block on a full pipe.
        err: list[str] = []
        drain = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)  # type: ignore[arg-type]
        drain.start()
        assert proc.stdout is not None
        for line in proc.stdout:
            if on_line:
                on_line(line)
            elif on_progress and duration and line.startswith("out_time_us="):
                try:
                    done = int(line.split("=", 1)[1]) / 1_000_000
                except ValueError:
                    continue
                on_progress(max(0.0, min(1.0, done / duration)))
        proc.wait()
        drain.join(timeout=5)
        with self._lock:
            self._proc = None
        if self._cancelled.is_set():
            raise Cancelled
        if proc.returncode != 0:
            raise FFmpegError(_last_line("".join(err)) or f"FFmpeg stopped with code {proc.returncode}")

    def output(self, cmd: list[str]) -> bytes:
        """Run ``cmd`` and return its stdout (for PCM)."""
        if self._cancelled.is_set():
            raise Cancelled
        with self._lock:
            self._proc = proc = _popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        out, err = proc.communicate()
        with self._lock:
            self._proc = None
        if self._cancelled.is_set():
            raise Cancelled
        if proc.returncode != 0:
            raise FFmpegError(_last_line(err.decode("utf-8", "replace")) or "FFmpeg couldn't read the audio")
        return out
