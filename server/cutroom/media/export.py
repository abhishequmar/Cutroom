"""The final export as FFmpeg commands. Pure, so it is testable without FFmpeg.

An export runs in two kinds of pass, so memory stays flat however long the edit is:

1. **One segment per clip**, from the original file: trim to the clip's frames,
   crop, scale to the output size (with bars if the crop's shape doesn't match the
   format, never stretched), encode H.264. The clip's own sound is written beside
   it as a WAV of exactly the same length.
2. **The final pass** joins the segments without re-encoding (concat demuxer, stream
   copy), joins the clip sound the same way, mixes in every soundtrack and encodes
   the AAC track.

Timing follows the sequence's frame rate: clip boundaries are rounded to whole
frames on the timeline (``frame_spans``), so the export is exactly
``sum(frames) / fps`` long and cuts never drift.

**Exact in-points on Quick Sync.** FFmpeg's accurate seek comes out three frames
early when Quick Sync decodes (checked on DJI HEVC 10-bit: the first frame matched
source frame n-3). So segments seek with ``-copyts -start_at_zero`` and cut with a
``trim`` filter on the file's own timestamps, which lands on the right frame on
both GPU and CPU.

**Crops on rotated footage.** Crops are fractions of the upright frame. Quick Sync
works on the stored (sideways) frame, so the crop is mapped into stored
orientation (``stored_crop``), cropped and scaled there, and the small result is
turned upright on the CPU, as the proxy does.

**The mix follows the preview** (``web/src/lib/mix.ts``): linear fades, music past
the end of the video fading over its last 2 s, ducking under speech by
``amountDb`` interpolated in dB with a 0.2 s attack and 0.6 s release, gaps under
1 s bridged, no ducking while clip audio is muted or at 0. Each song's level is one
``volume`` expression of timeline time. A limiter at the end only catches peaks
the sum pushes over full scale.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Literal

from ..framing import SHAPE_TOLERANCE
from ..models import Crop, Format, MusicItem, Soundtrack, Timeline, TrackMix
from .ffmpeg import Encoder, Tools, _base, _progress
from .probe import MediaInfo

Preset = Literal["full", "half"]
PRESETS: dict[str, float] = {"full": 1.0, "half": 0.5}

AUDIO_RATE = 48000
AUDIO_BITRATE = "256k"
# Bits per pixel per frame: 3840×2160 at 29.97 fps comes to about 40 Mbit/s.
BITS_PER_PIXEL = 0.16
QSV_DEVICE = ["-init_hw_device", "qsv=qs:hw_any,child_device_type=dxva2"]
BT709 = "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv"
ROTATE_FILTERS = {90: "transpose=clock", 180: "hflip,vflip", 270: "transpose=cclock"}

# The preview mix's rules (mix.ts).
PAST_END_FADE = 2.0
DUCK_ATTACK = 0.2
DUCK_RELEASE = 0.6
DUCK_BRIDGE = 1.0
# Samples per audio frame in the mix, so volume curves step every 10 ms.
MIX_STEP = 480


# Sizes and timing


def even(n: float) -> int:
    return max(2, int(round(n / 2)) * 2)


def output_size(fmt: Format, preset: Preset = "full") -> tuple[int, int]:
    scale = PRESETS[preset]
    return even(fmt.width * scale), even(fmt.height * scale)


def frame_rate(fps: float) -> Fraction:
    """The NTSC rates as their exact fractions (29.97 is 30000/1001), others as given."""
    for base in (24, 30, 60, 120):
        ntsc = Fraction(base * 1000, 1001)
        if abs(fps - float(ntsc)) < 0.01:
            return ntsc
    return Fraction(fps).limit_denominator(1001)


def rate_text(rate: Fraction) -> str:
    return f"{rate.numerator}/{rate.denominator}" if rate.denominator != 1 else str(rate.numerator)


def bitrate(size: tuple[int, int], rate: Fraction) -> int:
    return int(size[0] * size[1] * float(rate) * BITS_PER_PIXEL)


@dataclass(frozen=True)
class Span:
    """Where a clip lands in the export, in whole frames."""

    clip_id: str
    first: int  # first frame on the timeline
    frames: int

    def seconds(self, rate: Fraction) -> float:
        return self.frames / float(rate)


def frame_spans(timeline: Timeline, rate: Fraction) -> list[Span]:
    """Clip boundaries rounded to frames, so lengths add up exactly to the whole."""
    spans: list[Span] = []
    t = 0.0
    for clip in timeline.sequence:
        a = round(t * rate)
        t += clip.duration
        b = round(t * rate)
        spans.append(Span(clip.id, a, max(1, b - a)))
    return spans


# Crops


def stored_crop(crop: Crop, rotation: int) -> Crop:
    """The crop in the file's stored orientation, for a frame shown turned ``rotation``° clockwise."""
    x, y, w, h = crop.x, crop.y, crop.w, crop.h
    if rotation == 90:
        return Crop(x=y, y=max(0.0, 1 - x - w), w=h, h=w)
    if rotation == 270:
        return Crop(x=max(0.0, 1 - y - h), y=x, w=h, h=w)
    if rotation == 180:
        return Crop(x=max(0.0, 1 - x - w), y=max(0.0, 1 - y - h), w=w, h=h)
    return crop


def crop_pixels(size: tuple[int, int], crop: Crop) -> tuple[int, int, int, int]:
    """``(w, h, x, y)`` in pixels, even, and inside the frame."""
    fw, fh = size
    w = min(even(fw * crop.w), fw - fw % 2)
    h = min(even(fh * crop.h), fh - fh % 2)
    x = min(int(round(fw * crop.x / 2)) * 2, fw - w)
    y = min(int(round(fh * crop.y / 2)) * 2, fh - h)
    return w, h, max(0, x), max(0, y)


def fit_inside(src: tuple[int, int], box: tuple[int, int]) -> tuple[int, int]:
    """The largest even size with ``src``'s shape inside ``box``: a matching crop fills it exactly."""
    sw, sh = src
    bw, bh = box
    # Within 2 % counts as the same shape, as in the Output view (frame.ts matchesShape).
    if abs((sw / sh) / (bw / bh) - 1) <= SHAPE_TOLERANCE:
        return bw, bh
    scale = min(bw / sw, bh / sh)
    return min(bw, even(sw * scale)), min(bh, even(sh * scale))


@dataclass(frozen=True)
class Source:
    """What a segment needs to know about its original file."""

    path: Path
    info: MediaInfo

    @property
    def stored(self) -> tuple[int, int]:
        assert self.info.width and self.info.height
        return self.info.width, self.info.height

    @property
    def upright(self) -> tuple[int, int]:
        size = self.info.display_size
        assert size
        return size


def qsv_usable(info: MediaInfo) -> bool:
    return info.video_codec in ("h264", "hevc") and info.rotation in (0, 90, 180, 270)


def speed_pts(speed: float) -> str:
    """The ``setpts`` expression that starts the clip at zero and plays it at ``speed``."""
    if abs(speed - 1) <= 1e-6:
        return "PTS-STARTPTS"
    return f"(PTS-STARTPTS)/{_n(speed)}"


def video_filter(
    src: Source, crop: Crop, out: tuple[int, int], rate: Fraction, start: float, encoder: Encoder, speed: float = 1.0
) -> str:
    """Trim to the in-point, retime, set the frame rate, crop, scale (with bars when shapes differ), tag as BT.709.

    Speed is applied before the frame rate, so 100 fps footage at 0.25× shows every
    source frame at 25 fps, and 50 fps footage at 0.5× likewise.
    """
    rotation = src.info.rotation if src.info.rotation in ROTATE_FILTERS else 0
    cw, ch, _, _ = crop_pixels(src.upright, crop)
    fw, fh = fit_inside((cw, ch), out)
    pad = (fw, fh) != out
    head = f"trim=start={start:.6f},setpts={speed_pts(speed)},fps={rate_text(rate)}"
    bars = f",pad={out[0]}:{out[1]}:(ow-iw)/2:(oh-ih)/2:color=black" if pad else ""
    if encoder == "qsv":
        sw, sh, sx, sy = crop_pixels(src.stored, stored_crop(crop, rotation))
        tw, th = (fh, fw) if rotation in (90, 270) else (fw, fh)
        chain = f"{head},vpp_qsv=cx={sx}:cy={sy}:cw={sw}:ch={sh}:w={tw}:h={th}:format=nv12,{BT709}"
        if rotation or pad:
            # The small frame is turned upright and padded on the CPU; the encoder takes it back.
            turn = f",{ROTATE_FILTERS[rotation]}" if rotation else ""
            chain += f",hwdownload,format=nv12{turn}{bars}"
        return chain
    _, _, x, y = crop_pixels(src.upright, crop)
    return f"{head},crop={cw}:{ch}:{x}:{y},scale={fw}:{fh}:flags=lanczos{bars},format=yuv420p,{BT709}"


def encoder_args(encoder: Encoder, size: tuple[int, int], rate: Fraction) -> list[str]:
    """H.264 High, no B-frames, so every segment joins cleanly with a stream copy."""
    b = bitrate(size, rate)
    gop = str(max(1, round(float(rate) * 2)))
    rate_control = ["-b:v", str(b), "-maxrate", str(b * 3 // 2), "-bufsize", str(b * 2)]
    if encoder == "qsv":
        codec = ["-c:v", "h264_qsv", "-preset", "medium", "-profile:v", "high", *rate_control]
    else:
        codec = ["-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high", "-crf", "18",
                 "-maxrate", str(b * 3 // 2), "-bufsize", str(b * 2), "-threads", "4"]  # fmt: skip
    return [
        *codec, "-g", gop, "-bf", "0",
        "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv",
    ]  # fmt: skip


def segment_command(
    tools: Tools,
    src: Source,
    start: float,
    crop: Crop,
    frames: int,
    rate: Fraction,
    out: tuple[int, int],
    encoder: Encoder,
    video_dst: Path,
    audio_dst: Path,
    speed: float = 1.0,
) -> list[str]:
    """One clip: ``frames`` frames of video from ``start`` seconds into the original, and its sound.

    A clip at another speed gets silence for its sound, as the preview plays it.
    """
    seconds = frames / float(rate)
    samples = round(seconds * AUDIO_RATE)
    hw: list[str] = []
    if encoder == "qsv":
        if src.info.rotation:
            hw += ["-display_rotation:v:0", "0"]
        hw += [*QSV_DEVICE, "-hwaccel", "qsv", "-hwaccel_device", "qs", "-hwaccel_output_format", "qsv"]
    # Read a little past the clip so the frame-rate filter always has its last frame.
    read = f"{seconds * speed + 1.0:.3f}"
    inputs = [*hw, "-ss", f"{start:.6f}", "-t", read, "-copyts", "-start_at_zero", "-i", str(src.path)]
    if src.info.has_audio and abs(speed - 1) <= 1e-6:
        audio_in = f"[0:a:0]atrim=start={start:.6f},asetpts=PTS-STARTPTS,"
    else:
        inputs += ["-f", "lavfi", "-t", f"{seconds + 1.0:.3f}", "-i", f"anullsrc=r={AUDIO_RATE}:cl=stereo"]
        audio_in = "[1:a]"
    graph = (
        f"[0:v:0]{video_filter(src, crop, out, rate, start, encoder, speed)}[v];"
        f"{audio_in}aresample={AUDIO_RATE},aformat=sample_fmts=s16:channel_layouts=stereo,"
        f"apad,atrim=end_sample={samples}[a]"
    )
    return [
        *_base(tools), *_progress(), *inputs,
        "-filter_complex", graph,
        "-map", "[v]", "-frames:v", str(frames), *encoder_args(encoder, out, rate),
        "-an", "-map_metadata", "-1", "-f", "mp4", str(video_dst),
        "-map", "[a]", "-c:a", "pcm_s16le", "-f", "wav", str(audio_dst),
    ]  # fmt: skip


def concat_list(files: Sequence[Path], outpoints: Sequence[float | None] | None = None) -> str:
    """A concat-demuxer list. ``outpoints`` cut a file short (a segment that came out a frame short)."""
    lines = ["ffconcat version 1.0"]
    for i, f in enumerate(files):
        path = f.resolve().as_posix().replace("'", "'\\''")
        lines.append(f"file '{path}'")
        if outpoints and outpoints[i] is not None:
            lines.append(f"outpoint {outpoints[i]:.6f}")
    return "\n".join(lines) + "\n"


# The mix (same rules as web/src/lib/mix.ts)

Range = tuple[float, float]
SpeechOf = Callable[[str], Sequence[tuple[float, float]] | None]


def speech_on_timeline(timeline: Timeline, speech_of: SpeechOf, bridge: float = DUCK_BRIDGE) -> list[Range]:
    """Where someone speaks on the timeline, sorted, with gaps under ``bridge`` merged."""
    raw: list[Range] = []
    at = 0.0
    for c in timeline.sequence:
        ranges = speech_of(c.source)
        if c.retimed:
            pass  # its sound is left out, so no one is heard
        elif ranges is not None:
            for a, b in ranges:
                s, e = max(a, c.in_), min(b, c.out)
                if e > s:
                    raw.append((at + s - c.in_, at + e - c.in_))
        elif c.speech:
            raw.append((at, at + c.duration))
        at += c.duration
    raw.sort()
    out: list[list[float]] = []
    for s, e in raw:
        if out and s - out[-1][1] < bridge:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


def clip_audible(clip_audio: TrackMix) -> bool:
    return not clip_audio.mute and clip_audio.volume > 0


def _n(x: float) -> str:
    """A number for an FFmpeg expression, wrapped so a negative one reads correctly after a minus."""
    text = f"{x:.6f}".rstrip("0").rstrip(".")
    if text in ("", "-0"):
        text = "0"
    return f"({text})" if x < 0 else text


def duck_depth_expr(ranges: Sequence[Range], attack: float = DUCK_ATTACK, release: float = DUCK_RELEASE) -> str | None:
    """0–1 dip depth at ``t``: a ramp up over ``attack`` before each range, back down over ``release`` after."""
    terms = [
        f"min(clip((t-{_n(s - attack)})/{_n(attack)},0,1),clip(({_n(e + release)}-t)/{_n(release)},0,1))"
        for s, e in ranges
    ]
    if not terms:
        return None
    expr = terms[-1]
    for term in reversed(terms[:-1]):
        expr = f"max({term},{expr})"
    return expr


def item_gain_expr(
    track: Soundtrack, item: MusicItem, video_end: float, speech: Sequence[Range], clip_on: bool
) -> str:
    """A song's level at timeline time ``t``: fades × track volume × ducking."""
    start, end = item.start, item.end
    parts = [_n(track.volume)]
    if item.fade_in > 0:
        parts.append(f"clip((t-{_n(start)})/{_n(item.fade_in)},0,1)")
    if item.fade_out > 0:
        parts.append(f"clip(({_n(end)}-t)/{_n(item.fade_out)},0,1)")
    if video_end > 0 and end > video_end + 1e-3:
        fade = min(PAST_END_FADE, video_end)
        parts.append(f"clip(({_n(video_end)}-t)/{_n(fade)},0,1)")
    if track.duck.on and clip_on:
        near = [(s, e) for s, e in speech if e + DUCK_RELEASE > start and s - DUCK_ATTACK < end]
        depth = duck_depth_expr(near)
        if depth:
            parts.append(f"pow(10,{_n(track.duck.amount_db)}*{depth}/20)")
    return "*".join(parts)


@dataclass(frozen=True)
class SongInput:
    """A song placed on a soundtrack, read from its original file."""

    track: Soundtrack
    item: MusicItem
    path: Path


def audible_songs(timeline: Timeline, video_end: float, paths: dict[str, Path]) -> list[SongInput]:
    """Songs that can be heard: on an unmuted soundtrack with volume, starting before the video ends."""
    out: list[SongInput] = []
    for track in timeline.audio.soundtracks:
        if track.mute or track.volume <= 0:
            continue
        for item in sorted(track.items, key=lambda i: i.start):
            if item.start >= video_end - 1e-3 or item.source not in paths:
                continue
            out.append(SongInput(track, item, paths[item.source]))
    return out


def mix_graph(timeline: Timeline, songs: Sequence[SongInput], video_end: float, speech: Sequence[Range]) -> str:
    """The audio filter graph. Input 1 is the joined clip sound; songs follow from input 2."""
    clip_mix = timeline.audio.clip_audio
    clip_on = clip_audible(clip_mix)
    clip_gain = clip_mix.volume if clip_on else 0
    lines = [f"[1:a]aformat=sample_fmts=fltp:channel_layouts=stereo,volume={_n(clip_gain)}[a0]"]
    for k, song in enumerate(songs, start=1):
        delay = round(song.item.start * AUDIO_RATE)
        expr = item_gain_expr(song.track, song.item, video_end, speech, clip_on)
        lines.append(
            f"[{k + 1}:a]aresample={AUDIO_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"asetpts=PTS-STARTPTS,adelay=delays={delay}S:all=1,asetnsamples=n={MIX_STEP},"
            f"volume=eval=frame:volume='{expr}'[a{k}]"
        )
    labels = "".join(f"[a{k}]" for k in range(len(songs) + 1))
    limiter = "alimiter=limit=0.98:level=0:latency=1"
    if songs:
        lines.append(f"{labels}amix=inputs={len(songs) + 1}:normalize=0:duration=first:dropout_transition=0,{limiter}[aout]")
    else:
        lines.append(f"[a0]{limiter}[aout]")
    return ";\n".join(lines) + "\n"


def final_command(
    tools: Tools,
    video_list: Path,
    audio_list: Path,
    graph_file: Path,
    songs: Sequence[SongInput],
    seconds: float,
    dst: Path,
) -> list[str]:
    """Join the segments (stream copy), mix the sound, write the MP4."""
    song_inputs: list[str] = []
    for s in songs:
        song_inputs += ["-ss", f"{s.item.in_:.6f}", "-t", f"{s.item.duration:.6f}", "-i", str(s.path)]
    return [
        *_base(tools), *_progress(),
        "-f", "concat", "-safe", "0", "-i", str(video_list),
        "-f", "concat", "-safe", "0", "-i", str(audio_list),
        *song_inputs,
        "-/filter_complex", str(graph_file),
        "-map", "0:v:0", "-map", "[aout]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", AUDIO_BITRATE, "-ar", str(AUDIO_RATE),
        "-t", f"{seconds:.6f}", "-map_metadata", "-1", "-movflags", "+faststart", "-f", "mp4", str(dst),
    ]  # fmt: skip
