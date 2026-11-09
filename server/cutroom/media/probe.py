"""Turn ffprobe's JSON into the few facts Cutroom needs. Pure, so it is testable without FFmpeg."""

from __future__ import annotations

from fractions import Fraction
from typing import Literal

from pydantic import Field

from ..models import Model

MediaKind = Literal["video", "song"]

PROBE_ARGS = [
    "-v", "error",
    "-show_entries",
    "stream=index,codec_type,codec_name,profile,width,height,pix_fmt,r_frame_rate,avg_frame_rate,"
    "sample_rate,channels,duration:stream_disposition=attached_pic:stream_tags=rotate:"
    "stream_side_data=rotation:format=duration,size,bit_rate:format_tags=creation_time",
    "-of", "json",
]  # fmt: skip


class ProbeError(ValueError):
    pass


class MediaInfo(Model):
    kind: MediaKind
    duration: float = Field(gt=0)
    # Video only
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    video_codec: str | None = None
    bit_depth: int | None = None
    # Degrees clockwise the picture must be turned for display (phone footage).
    rotation: int = 0
    # Stream index of an embedded still (DJI preview frame, cover art), for instant thumbnails.
    preview_stream: int | None = None
    # Audio
    has_audio: bool = False
    audio_codec: str | None = None
    sample_rate: int | None = None
    channels: int | None = None
    bit_rate: int | None = None
    created: str | None = None

    @property
    def display_size(self) -> tuple[int, int] | None:
        """Width and height as shown, after rotation."""
        if self.width is None or self.height is None:
            return None
        if self.rotation % 180:
            return self.height, self.width
        return self.width, self.height


def _rate(text: str | None) -> float | None:
    if not text or text in ("0/0", "0"):
        return None
    try:
        value = float(Fraction(text))
    except (ValueError, ZeroDivisionError):
        return None
    return value if 0 < value <= 1000 else None


def _bit_depth(pix_fmt: str | None, profile: str | None) -> int | None:
    if pix_fmt:
        for depth in (16, 12, 10):
            if f"p{depth}" in pix_fmt:
                return depth
        return 8
    if profile and "10" in profile:
        return 10
    return None


def _rotation(stream: dict) -> int:
    """Degrees clockwise. The display matrix counts counter-clockwise; the old ``rotate`` tag clockwise."""
    try:
        for side in stream.get("side_data_list") or []:
            if "rotation" in side:
                return round(-float(side["rotation"])) % 360
        tag = (stream.get("tags") or {}).get("rotate")
        return round(float(tag)) % 360 if tag is not None else 0
    except (TypeError, ValueError):
        return 0


def _int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def parse_probe(data: dict) -> MediaInfo:
    """Read ``ffprobe -of json`` output for a video or audio file."""
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    video = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video"
            and not (s.get("disposition") or {}).get("attached_pic")
            # Cover art and DJI's thumbnail track are single MJPEG/PNG frames.
            and s.get("codec_name") not in ("mjpeg", "png", "bmp")
        ),
        None,
    )
    preview = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video"
            and s is not video
            and ((s.get("disposition") or {}).get("attached_pic") or s.get("codec_name") in ("mjpeg", "png"))
            and (_int(s.get("width")) or 0) >= 160
        ),
        None,
    )
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if video is None and audio is None:
        raise ProbeError("No video or audio stream")

    duration = None
    for source in (fmt, video or {}, audio or {}):
        try:
            duration = float(source.get("duration"))
            break
        except (TypeError, ValueError):
            continue
    if not duration or duration <= 0:
        raise ProbeError("Can't tell how long it is")

    common = {
        "duration": duration,
        "has_audio": audio is not None,
        "audio_codec": audio.get("codec_name") if audio else None,
        "sample_rate": _int(audio.get("sample_rate")) if audio else None,
        "channels": _int(audio.get("channels")) if audio else None,
        "bit_rate": _int(fmt.get("bit_rate")),
        "created": (fmt.get("tags") or {}).get("creation_time"),
    }
    if video is None:
        return MediaInfo(kind="song", **common)
    return MediaInfo(
        kind="video",
        width=_int(video.get("width")),
        height=_int(video.get("height")),
        fps=_rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate")),
        video_codec=video.get("codec_name"),
        bit_depth=_bit_depth(video.get("pix_fmt"), video.get("profile")),
        rotation=_rotation(video),
        preview_stream=_int(preview.get("index")) if preview else None,
        **common,
    )
