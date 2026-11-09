"""Analysis: how Claude "sees" and "hears" the material.

Videos get a transcript with word timings (faster-whisper, small model, int8 on the
CPU), a silence map, speech ranges, scene cuts (PySceneDetect on the proxy) and a
contact sheet: a few labelled frames per scene in one JPEG. Songs get tempo, beats,
bars, loudness and quiet sections (librosa).

The heavy work runs in its own process (``python -m cutroom.media.analysis``),
started by the job queue at below-normal priority. That keeps the server light,
returns Whisper's memory as soon as a clip is done, and lets a job be stopped by
killing the process. The process prints ``@progress <0-1> <step>`` lines and writes
``analysis.json`` (plus ``contact.jpg`` for videos) under a temporary name, renamed
when whole.

Everything above the "Heavy work" line is pure Python with no third-party imports,
so the server can build commands and compact summaries without loading NumPy.
"""

from __future__ import annotations

import json
import math
import os
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

ANALYSIS_VERSION = 1

# Silence map: audio levels measured in windows of this many per second.
LEVELS_PER_SECOND = 20
MIN_SILENCE = 0.4  # seconds
# A click or a breath this short doesn't split a silence in two.
SILENCE_BRIDGE = 0.2
MIN_QUIET_MUSIC = 2.0

# Speech: words closer than this join into one range; a clip "has speech" from this much.
SPEECH_GAP = 0.6
MIN_SPEECH = 1.0
MIN_WORDS = 3

# Contact sheets
SHEET_MAX_FRAMES = 24
SHEET_MIN_FRAMES = 4
SECONDS_PER_FRAME = 2.0
TILE_BOX = (320, 180)  # landscape; swapped for portrait
SHEET_COLUMNS = {"landscape": 4, "portrait": 6}

# Scene detection: a cut must be at least this long after the last one.
MIN_SCENE = 0.6

WHISPER_MODEL = "small"
SONG_RATE = 22050
BEATS_PER_BAR = 4

Range = tuple[float, float]


def _r(x: float, places: int = 2) -> float:
    return round(float(x), places)


# Silence and speech


def silence_threshold(levels_db: Sequence[float]) -> float:
    """dBFS below which audio counts as silent: a little above the clip's noise floor.

    Kept between -55 and -35 dB, so a hissy clip still finds its pauses and a clean
    one doesn't call quiet speech silence.
    """
    if not levels_db:
        return -50.0
    ordered = sorted(levels_db)
    floor = ordered[int(len(ordered) * 0.1)]
    return max(-55.0, min(-35.0, floor + 6.0))


def quiet_ranges(levels_db: Sequence[float], per_second: float, threshold: float, min_len: float) -> list[Range]:
    """Stretches where every level is below ``threshold`` for at least ``min_len`` seconds."""
    out: list[Range] = []
    start: int | None = None
    for i, level in enumerate([*levels_db, math.inf]):
        if level < threshold:
            if start is None:
                start = i
        elif start is not None:
            if (i - start) / per_second >= min_len:
                out.append((_r(start / per_second), _r(i / per_second)))
            start = None
    return out


def merge_ranges(ranges: Iterable[Range], gap: float) -> list[Range]:
    """Sort and join ranges that overlap or sit within ``gap`` seconds of each other."""
    merged: list[list[float]] = []
    for s, e in sorted(ranges):
        if merged and s - merged[-1][1] <= gap:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(_r(s), _r(e)) for s, e in merged]


def speech_ranges(segments: Sequence[dict]) -> list[Range]:
    """Where someone is talking, from transcript words (or whole segments without words)."""
    spans: list[Range] = []
    for seg in segments:
        words = seg.get("words") or []
        if words:
            spans.extend((w["start"], w["end"]) for w in words)
        else:
            spans.append((seg["start"], seg["end"]))
    return merge_ranges(spans, SPEECH_GAP)


def has_speech(segments: Sequence[dict], ranges: Sequence[Range]) -> bool:
    words = sum(len(s.get("words") or s.get("text", "").split()) for s in segments)
    return words >= MIN_WORDS and sum(e - s for s, e in ranges) >= MIN_SPEECH


def overlap(ranges: Sequence[Range], start: float, end: float) -> float:
    return sum(max(0.0, min(e, end) - max(s, start)) for s, e in ranges)


def speech_in(ranges: Sequence[Range], start: float, end: float) -> bool:
    """Whether a clip cut from ``start`` to ``end`` has someone talking in it (for ducking)."""
    return overlap(ranges, start, end) >= min(0.5, (end - start) * 0.5)


# Contact sheets


def contact_frames(scenes: Sequence[Range], duration: float) -> list[tuple[float, int]]:
    """Times to show on the contact sheet, as ``(seconds, scene number from 1)``.

    Every scene gets at least one frame; the rest of the budget (about one frame per
    two seconds, 4 to 24 in all) goes to scenes in proportion to their length, spread
    evenly inside each. With more scenes than the budget, the longest scenes win.
    """
    if not scenes:
        scenes = [(0.0, duration)]
    budget = max(SHEET_MIN_FRAMES, min(SHEET_MAX_FRAMES, round(duration / SECONDS_PER_FRAME)))
    lengths = [max(0.0, e - s) for s, e in scenes]
    if len(scenes) >= budget:
        keep = sorted(sorted(range(len(scenes)), key=lambda i: -lengths[i])[:budget])
        counts = {i: 1 for i in keep}
    else:
        total = sum(lengths) or 1.0
        shares = [length / total * budget for length in lengths]
        counts = {i: max(1, int(share)) for i, share in enumerate(shares)}
        while sum(counts.values()) > budget:  # short scenes took their one frame from the rest
            counts[max(counts, key=lambda i: counts[i])] -= 1
        left = budget - sum(counts.values())
        by_remainder = sorted(range(len(scenes)), key=lambda i: -(shares[i] - int(shares[i])))
        for i in by_remainder[:left]:
            counts[i] += 1
    frames: list[tuple[float, int]] = []
    for i, n in sorted(counts.items()):
        s, e = scenes[i]
        for k in range(n):
            t = s + (e - s) * (k + 0.5) / n
            frames.append((_r(min(t, max(0.0, duration - 0.05))), i + 1))
    return frames


def tile_size(width: int, height: int) -> tuple[int, int]:
    box = TILE_BOX if width >= height else (TILE_BOX[1], TILE_BOX[0])
    scale = min(box[0] / width, box[1] / height)
    return max(2, round(width * scale)), max(2, round(height * scale))


def sheet_columns(width: int, height: int, frames: int) -> int:
    return min(frames, SHEET_COLUMNS["landscape" if width >= height else "portrait"]) or 1


def timecode(t: float) -> str:
    m, s = divmod(max(0.0, t), 60)
    return f"{int(m)}:{s:04.1f}"


# Music


def downbeat_phase(strengths: Sequence[float], per_bar: int = BEATS_PER_BAR) -> int:
    """Which beat (0 to per_bar-1) starts each bar: the phase with the strongest beats."""
    if len(strengths) < per_bar:
        return 0
    totals = []
    for p in range(per_bar):
        picked = strengths[p::per_bar]
        totals.append(sum(picked) / len(picked))
    return max(range(per_bar), key=lambda p: (totals[p], -p))


def bars_from_beats(beats: Sequence[float], phase: int, per_bar: int = BEATS_PER_BAR) -> list[float]:
    return [_r(b) for b in beats[phase::per_bar]]


def bar_energy(bars: Sequence[float], levels_db: Sequence[float], per_second: float, duration: float) -> list[int]:
    """Loudness of each bar in dB below the loudest bar (0 is the loudest)."""
    if not bars:
        return []
    edges = [*bars, duration]
    means: list[float] = []
    for s, e in zip(edges, edges[1:]):
        window = levels_db[int(s * per_second) : max(int(s * per_second) + 1, int(e * per_second))]
        # Average power, not average dB, so a loud hit isn't drowned by the gaps around it.
        power = sum(10 ** (v / 10) for v in window) / len(window) if window else 1e-10
        means.append(10 * math.log10(max(power, 1e-10)))
    top = max(means)
    return [round(m - top) for m in means]


def loudest_stretch(bars: Sequence[float], energy: Sequence[int], span: int = 8) -> Range | None:
    """The ``span`` bars in a row with the most energy: usually the chorus or the drop."""
    if len(bars) < 2 or not energy:
        return None
    span = min(span, len(bars) - 1)
    best = max(range(len(bars) - span), key=lambda i: sum(energy[i : i + span]))
    return (_r(bars[best]), _r(bars[best + span]))


# What clients get: compact summaries


def compact_video(data: dict, words: bool = False) -> dict:
    """The analysis Claude reads: text first, word timings only on request."""
    transcript = []
    for seg in data.get("transcript", []):
        entry: dict = {"start": _r(seg["start"], 1), "end": _r(seg["end"], 1), "text": seg["text"].strip()}
        if words:
            entry["words"] = [[_r(w["start"]), _r(w["end"]), w["word"].strip()] for w in seg.get("words", [])]
        transcript.append(entry)
    out = {
        "duration": data["duration"],
        "speech": data.get("speech", False),
        "language": data.get("language"),
        "transcript": transcript,
        "speechRanges": data.get("speechRanges", []),
        "silences": data.get("silences", []),
        "scenes": [[s["start"], s["end"]] for s in data.get("scenes", [])],
    }
    if not data.get("transcribed", True):
        out["note"] = "Speech-to-text was off for this clip, so there is no transcript."
    if not data.get("hasAudio", True):
        out["note"] = "This clip has no sound."
    return {k: v for k, v in out.items() if v is not None}


def compact_song(data: dict, beats: bool = False) -> dict:
    out = {
        "duration": data["duration"],
        "tempo": data["tempo"],
        "beatsPerBar": data["beatsPerBar"],
        "firstDownbeat": data["bars"][0] if data["bars"] else None,
        "bars": data["bars"],
        "barEnergyDb": data.get("barEnergy", []),
        "loudness": data.get("loudness"),
        "loudest": data.get("loudest"),
        "quiet": data.get("quiet", []),
    }
    if beats:
        out["beats"] = data["beats"]
    return out


def overview(kind: str, data: dict) -> dict:
    """One line's worth per item, for listing the whole bin."""
    if kind == "song":
        return {"tempo": data["tempo"], "bars": len(data["bars"]), "loudest": data.get("loudest")}
    text = " ".join(s["text"].strip() for s in data.get("transcript", []))
    return {
        "speech": data.get("speech", False),
        "scenes": len(data.get("scenes", [])),
        "words": sum(len(s.get("words", [])) for s in data.get("transcript", [])),
        "opening": (text[:117] + "...") if len(text) > 120 else text,
    }


# The command the job queue runs


def command(
    kind: str, out_dir: Path, ffmpeg: str, *, proxy: Path | None = None, speech: Path | None = None,
    audio: Path | None = None, duration: float, transcribe: bool = True, model: str = WHISPER_MODEL,
) -> list[str]:  # fmt: skip
    cmd = [sys.executable, "-m", "cutroom.media.analysis", kind, "--out", str(out_dir), "--ffmpeg", ffmpeg,
           "--duration", f"{duration:.3f}"]  # fmt: skip
    if kind == "video":
        assert proxy is not None
        cmd += ["--proxy", str(proxy)]
        if speech is not None:
            cmd += ["--speech", str(speech)]
        if transcribe:
            cmd += ["--model", model]
    else:
        assert audio is not None
        cmd += ["--audio", str(audio)]
    return cmd


def parse_progress(line: str) -> tuple[float, str] | None:
    if not line.startswith("@progress "):
        return None
    parts = line.rstrip("\n").split(" ", 2)
    try:
        return max(0.0, min(1.0, float(parts[1]))), (parts[2] if len(parts) > 2 else "")
    except (IndexError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Heavy work: only ever imported in the analysis process.


class AnalysisError(RuntimeError):
    pass


def _say(fraction: float, step: str) -> None:
    print(f"@progress {fraction:.3f} {step}", flush=True)


def _write_json(path: Path, data: dict) -> None:
    part = path.with_name(f"{path.stem}.part{path.suffix}")
    part.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    os.replace(part, path)


def _levels_db(samples, rate: int, per_second: int):  # type: ignore[no-untyped-def]
    """RMS level in dBFS of each window."""
    import numpy as np

    step = rate // per_second
    n = len(samples) // step
    if n == 0:
        return np.zeros(0)
    frames = samples[: n * step].reshape(n, step).astype(np.float64)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    return 20 * np.log10(np.maximum(rms, 1e-5))


def _read_wav(path: Path):  # type: ignore[no-untyped-def]
    import wave

    import numpy as np

    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1:
            raise AnalysisError("The speech audio isn't 16-bit mono")
        rate = w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    return data, rate


def _load_whisper(model: str):  # type: ignore[no-untyped-def]
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    from faster_whisper import WhisperModel

    threads = max(1, min(4, (os.cpu_count() or 2) // 2))
    try:
        return WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=threads, local_files_only=True)
    except Exception:  # noqa: BLE001 - not downloaded yet
        _say(0.0, "Downloading the speech model (first time only)")
        return WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=threads)


def transcribe(wav: Path, samples, model: str, duration: float, start: float, span: float) -> dict:  # type: ignore[no-untyped-def]
    """Transcript with word timings. Cached next to the analysis, since it's the slow part.

    Whisper gets the 16 kHz samples already read, rather than the file: its own
    decoder (PyAV) is skipped, which also avoids PyAV version mismatches.
    """
    cache = wav.with_name("transcript.json")
    if cache.is_file():
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data.get("model") == model:
            return data
    _say(start, "Loading the speech model")
    whisper = _load_whisper(model)
    _say(start, "Transcribing")
    segments, info = whisper.transcribe(
        samples, beam_size=2, word_timestamps=True, vad_filter=True,
        condition_on_previous_text=False, vad_parameters={"min_silence_duration_ms": 500},
    )  # fmt: skip
    out = []
    for seg in segments:
        _say(start + span * min(1.0, seg.end / duration), "Transcribing")
        # Wind, engines and music make Whisper invent words; drop segments it doubts.
        if seg.no_speech_prob > 0.6 and seg.avg_logprob < -0.8:
            continue
        words = [
            {"start": _r(w.start), "end": _r(w.end), "word": w.word, "p": _r(w.probability)}
            for w in (seg.words or [])
        ]
        if words and sum(w["p"] for w in words) / len(words) < 0.3:
            continue
        out.append({"start": _r(seg.start), "end": _r(seg.end), "text": seg.text.strip(), "words": words})
    data = {"model": model, "language": info.language, "languageProbability": _r(info.language_probability), "segments": out}
    _write_json(cache, data)
    return data


def detect_scenes(proxy: Path, duration: float) -> list[Range]:
    from scenedetect import AdaptiveDetector, detect

    found = detect(str(proxy), AdaptiveDetector(min_scene_len=f"{MIN_SCENE}s"))
    scenes = [(_r(s.seconds), _r(e.seconds)) for s, e in found]
    if not scenes:
        return [(0.0, _r(duration))]
    # Close any gap at the ends so scenes cover the whole clip.
    first, last = scenes[0], scenes[-1]
    scenes[0] = (0.0, first[1])
    scenes[-1] = (last[0], _r(max(last[1], duration)))
    return scenes


def make_contact_sheet(proxy: Path, frames: list[tuple[float, int]], dst: Path) -> dict:
    """Grab each frame from the proxy and lay them out in a labelled grid."""
    import cv2
    import numpy as np

    cap = cv2.VideoCapture(str(proxy))
    if not cap.isOpened():
        raise AnalysisError("Couldn't open the proxy to make a contact sheet")
    width, height = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    tw, th = tile_size(width, height)
    cols = sheet_columns(width, height, len(frames))
    rows = math.ceil(len(frames) / cols)
    gap = 4
    sheet = np.full((rows * (th + gap) + gap, cols * (tw + gap) + gap, 3), 24, dtype=np.uint8)
    font = cv2.FONT_HERSHEY_SIMPLEX
    for n, (t, scene) in enumerate(frames):
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, frame = cap.read()
        tile = cv2.resize(frame, (tw, th), interpolation=cv2.INTER_AREA) if ok else np.zeros((th, tw, 3), np.uint8)
        label = f"{n + 1}  {timecode(t)}  S{scene}"
        (lw, lh), base = cv2.getTextSize(label, font, 0.45, 1)
        cv2.rectangle(tile, (0, th - lh - base - 6), (lw + 8, th), (0, 0, 0), -1)
        cv2.putText(tile, label, (4, th - base - 3), font, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
        r, c = divmod(n, cols)
        y, x = gap + r * (th + gap), gap + c * (tw + gap)
        sheet[y : y + th, x : x + tw] = tile
    cap.release()
    ok, jpg = cv2.imencode(".jpg", sheet, [cv2.IMWRITE_JPEG_QUALITY, 80])
    if not ok:
        raise AnalysisError("Couldn't save the contact sheet")
    part = dst.with_name(f"{dst.stem}.part{dst.suffix}")
    part.write_bytes(jpg.tobytes())
    os.replace(part, dst)
    return {
        "file": dst.name, "columns": cols, "tile": [tw, th],
        "frames": [{"n": i + 1, "t": t, "scene": s} for i, (t, s) in enumerate(frames)],
    }  # fmt: skip


def analyse_video(out: Path, proxy: Path, speech: Path | None, duration: float, model: str | None) -> dict:
    data: dict = {"version": ANALYSIS_VERSION, "kind": "video", "duration": _r(duration), "hasAudio": speech is not None}
    span_tx = 0.75 if (speech and model) else 0.0
    if speech is not None:
        _say(0.01, "Measuring sound")
        samples, rate = _read_wav(speech)
        levels = [float(v) for v in _levels_db(samples, rate, LEVELS_PER_SECOND)]
        threshold = silence_threshold(levels)
        quiet = quiet_ranges(levels, LEVELS_PER_SECOND, threshold, MIN_SILENCE / 2)
        data["silences"] = [r for r in merge_ranges(quiet, SILENCE_BRIDGE) if r[1] - r[0] >= MIN_SILENCE]
        data["silenceThresholdDb"] = _r(threshold, 1)
        if model:
            if rate != 16000:
                raise AnalysisError(f"The speech audio is {rate} Hz; Whisper needs 16000")
            tx = transcribe(speech, samples, model, duration, 0.02, span_tx)
            segments = tx["segments"]
            data.update(language=tx["language"], languageProbability=tx["languageProbability"], transcript=segments)
        else:
            segments = []
            data["transcript"] = []
        data["transcribed"] = bool(model)
        ranges = speech_ranges(segments)
        data["speechRanges"] = ranges
        data["speech"] = has_speech(segments, ranges)
    else:
        data.update(transcript=[], silences=[], speechRanges=[], speech=False, transcribed=False)

    _say(0.02 + span_tx, "Finding scene cuts")
    scenes = detect_scenes(proxy, duration)
    data["scenes"] = [{"start": s, "end": e} for s, e in scenes]
    _say(0.9, "Making contact sheet")
    data["contactSheet"] = make_contact_sheet(proxy, contact_frames(scenes, duration), out / "contact.jpg")
    return data


def _decode_song(ffmpeg: str, src: Path):  # type: ignore[no-untyped-def]
    import subprocess

    import numpy as np

    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(src), "-map", "0:a:0", "-vn",
           "-ac", "1", "-ar", str(SONG_RATE), "-f", "f32le", "pipe:1"]  # fmt: skip
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(cmd, capture_output=True, creationflags=flags)
    if res.returncode != 0:
        lines = res.stderr.decode("utf-8", "replace").strip().splitlines()
        raise AnalysisError(lines[-1] if lines else "FFmpeg couldn't read the song")
    return np.frombuffer(res.stdout, dtype="<f4").copy()


def analyse_song(ffmpeg: str, audio: Path, duration: float) -> dict:
    _say(0.05, "Reading the song")
    y = _decode_song(ffmpeg, audio)
    _say(0.2, "Finding the beat")
    import librosa
    import numpy as np

    hop = 512
    onset = librosa.onset.onset_strength(y=y, sr=SONG_RATE, hop_length=hop)
    tempo, beat_frames = librosa.beat.beat_track(onset_envelope=onset, sr=SONG_RATE, hop_length=hop)
    tempo = float(np.atleast_1d(tempo)[0])
    beats = [_r(t) for t in librosa.frames_to_time(beat_frames, sr=SONG_RATE, hop_length=hop)]

    _say(0.6, "Finding the bars")
    # Bars start where the bass hits hardest: low-band energy plus onset strength at each beat.
    mel = librosa.feature.melspectrogram(y=y, sr=SONG_RATE, hop_length=hop, n_mels=32, fmax=8000)
    low = librosa.power_to_db(mel[:4]).mean(axis=0)
    low = (low - low.min()) / (np.ptp(low) or 1.0)
    on = onset / (onset.max() or 1.0)
    strengths = [float(low[min(f, len(low) - 1)] + on[min(f, len(on) - 1)]) for f in beat_frames]
    phase = downbeat_phase(strengths)
    bars = bars_from_beats(beats, phase)

    _say(0.8, "Measuring loudness")
    levels = [float(v) for v in _levels_db(y, SONG_RATE, LEVELS_PER_SECOND)]
    power = np.mean(np.square(y, dtype=np.float64)) if len(y) else 0.0
    loudness = {"rmsDb": _r(10 * math.log10(max(power, 1e-10)), 1), "peakDb": _r(20 * math.log10(max(float(np.abs(y).max()) if len(y) else 0.0, 1e-5)), 1)}  # noqa: E501
    ordered = sorted(levels)
    median = ordered[len(ordered) // 2] if ordered else -60.0
    quiet = quiet_ranges(levels, LEVELS_PER_SECOND, median - 10.0, MIN_QUIET_MUSIC)
    energy = bar_energy(bars, levels, LEVELS_PER_SECOND, duration)
    return {
        "version": ANALYSIS_VERSION, "kind": "song", "duration": _r(duration), "tempo": _r(tempo, 1),
        "beatsPerBar": BEATS_PER_BAR, "beats": beats, "bars": bars, "barEnergy": energy,
        "loudest": loudest_stretch(bars, energy), "loudness": loudness, "quiet": quiet,
    }  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="cutroom.media.analysis")
    p.add_argument("kind", choices=["video", "song"])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--ffmpeg", required=True)
    p.add_argument("--duration", type=float, required=True)
    p.add_argument("--proxy", type=Path)
    p.add_argument("--speech", type=Path)
    p.add_argument("--audio", type=Path)
    p.add_argument("--model")
    a = p.parse_args(argv)
    try:
        if a.kind == "video":
            speech = a.speech if a.speech and a.speech.is_file() else None
            data = analyse_video(a.out, a.proxy, speech, a.duration, a.model)
        else:
            data = analyse_song(a.ffmpeg, a.audio, a.duration)
        _write_json(a.out / "analysis.json", data)
        _say(1.0, "Done")
    except Exception as exc:  # noqa: BLE001 - reported to the bin as one plain line
        import traceback

        traceback.print_exc()
        print(f"Analysis failed: {exc}".splitlines()[0][:300], file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
