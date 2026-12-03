"""The timeline schema: what `timeline.json` holds, validated with Pydantic.

JSON uses camelCase (``setBy``, ``clipAudio``, ``amountDb``); Python uses
snake_case. Read with ``Timeline.model_validate(data)``, write with
``timeline.to_json_data()``.
"""

from __future__ import annotations

import re
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

Who = Literal["you", "claude", "app"]
Aspect = Literal["16:9", "9:16", "1:1", "4:5"]

MAX_SOUNDTRACKS = 4
# Clip speed: 0.1× (ten times slower) to 12× (twelve times faster).
MIN_SPEED = 0.1
MAX_SPEED = 12.0
# Float slack for fractions and times that come back from JSON or the UI.
EPS = 1e-6

ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class Model(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="forbid",
        validate_assignment=False,
    )


class Crop(Model):
    """A rectangle as fractions (0–1) of the source frame, so it fits proxy and original alike."""

    x: float = Field(0.0, ge=0, le=1)
    y: float = Field(0.0, ge=0, le=1)
    w: float = Field(1.0, gt=0, le=1)
    h: float = Field(1.0, gt=0, le=1)

    @model_validator(mode="after")
    def _inside_frame(self) -> Self:
        if self.x + self.w > 1 + EPS:
            raise ValueError(f"crop runs past the right edge (x {self.x} + w {self.w} > 1)")
        if self.y + self.h > 1 + EPS:
            raise ValueError(f"crop runs past the bottom edge (y {self.y} + h {self.h} > 1)")
        return self


class Format(Model):
    aspect: Aspect = "16:9"
    width: int = Field(3840, gt=0, le=16384)
    height: int = Field(2160, gt=0, le=16384)
    fps: float = Field(25, gt=0, le=240)
    # Who chose this format. Claude leaves a format you chose alone unless you ask.
    set_by: Who | None = None


class Clip(Model):
    """One shot on the video track. ``in``/``out`` are seconds inside the source file."""

    id: str = Field(pattern=ID_PATTERN)
    source: str = Field(min_length=1)
    in_: float = Field(0.0, alias="in", ge=0)
    out: float = Field(gt=0)
    crop: Crop = Field(default_factory=Crop)
    # Playback speed: 0.5 plays the shot at half speed (slow motion), so it lasts twice as long.
    speed: float = Field(1.0, ge=MIN_SPEED, le=MAX_SPEED)
    speech: bool = False
    set_by: Who | None = None

    @model_validator(mode="after")
    def _out_after_in(self) -> Self:
        if self.out <= self.in_ + EPS:
            raise ValueError(f"clip {self.id}: out ({self.out}) must be after in ({self.in_})")
        return self

    @property
    def source_length(self) -> float:
        """Seconds of the source file the clip uses."""
        return self.out - self.in_

    @property
    def duration(self) -> float:
        """Seconds the clip lasts on the timeline, after its speed."""
        return (self.out - self.in_) / self.speed

    @property
    def retimed(self) -> bool:
        """Not at normal speed. Its own sound is left out, as in the preview."""
        return abs(self.speed - 1) > EPS

    def source_at(self, offset: float) -> float:
        """Seconds in the source for ``offset`` timeline seconds into the clip."""
        return self.in_ + offset * self.speed


class TrackMix(Model):
    volume: float = Field(1.0, ge=0, le=1)
    mute: bool = False
    set_by: Who | None = None


class Duck(Model):
    """Lower a soundtrack while someone in the clip audio is speaking."""

    on: bool = False
    amount_db: float = Field(-12.0, ge=-60, le=0)


class MusicItem(Model):
    """A song placed on a soundtrack at ``start`` seconds on the timeline."""

    id: str = Field(pattern=ID_PATTERN)
    source: str = Field(min_length=1)
    start: float = Field(ge=0)
    in_: float = Field(0.0, alias="in", ge=0)
    out: float = Field(gt=0)
    fade_in: float = Field(0.0, ge=0)
    fade_out: float = Field(0.0, ge=0)
    set_by: Who | None = None

    @model_validator(mode="after")
    def _check_points(self) -> Self:
        if self.out <= self.in_ + EPS:
            raise ValueError(f"music {self.id}: out ({self.out}) must be after in ({self.in_})")
        if self.fade_in + self.fade_out > self.duration + EPS:
            raise ValueError(f"music {self.id}: fades are longer than the song")
        return self

    @property
    def duration(self) -> float:
        return self.out - self.in_

    @property
    def end(self) -> float:
        return self.start + self.duration


class Soundtrack(Model):
    id: str = Field(pattern=ID_PATTERN)
    volume: float = Field(0.8, ge=0, le=1)
    mute: bool = False
    duck: Duck = Field(default_factory=Duck)
    items: list[MusicItem] = Field(default_factory=list)
    set_by: Who | None = None

    @model_validator(mode="after")
    def _no_overlaps(self) -> Self:
        ordered = sorted(self.items, key=lambda i: i.start)
        for a, b in zip(ordered, ordered[1:]):
            if b.start < a.end - EPS:
                raise ValueError(
                    f"soundtrack {self.id}: {b.id} starts at {b.start:g}s, "
                    f"before {a.id} ends at {a.end:g}s"
                )
        return self


class Audio(Model):
    clip_audio: TrackMix = Field(default_factory=TrackMix)
    soundtracks: list[Soundtrack] = Field(default_factory=list, max_length=MAX_SOUNDTRACKS)


class Timeline(Model):
    project: str = Field(min_length=1)
    version: int = Field(0, ge=0)
    format: Format = Field(default_factory=Format)
    sequence: list[Clip] = Field(default_factory=list)
    audio: Audio = Field(default_factory=Audio)

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        seen: set[str] = set()
        for id_ in all_ids(self):
            if id_ in seen:
                raise ValueError(f"ID {id_!r} is used more than once")
            seen.add(id_)
        return self

    def to_json_data(self) -> dict:
        return self.model_dump(mode="json", by_alias=True)

    # Lookups by ID: commands never address things by position.

    def clip(self, clip_id: str) -> Clip | None:
        return next((c for c in self.sequence if c.id == clip_id), None)

    def soundtrack(self, track_id: str) -> Soundtrack | None:
        return next((t for t in self.audio.soundtracks if t.id == track_id), None)

    def music_item(self, item_id: str) -> tuple[Soundtrack, MusicItem] | None:
        for track in self.audio.soundtracks:
            for item in track.items:
                if item.id == item_id:
                    return track, item
        return None

    @property
    def duration(self) -> float:
        """Length of the video track. It has no gaps, so this is the sum of clip lengths."""
        return sum(c.duration for c in self.sequence)

    def clip_starts(self) -> dict[str, float]:
        """Where each clip begins on the timeline, in seconds."""
        starts: dict[str, float] = {}
        t = 0.0
        for c in self.sequence:
            starts[c.id] = t
            t += c.duration
        return starts


def all_ids(timeline: Timeline) -> list[str]:
    ids = [c.id for c in timeline.sequence]
    for track in timeline.audio.soundtracks:
        ids.append(track.id)
        ids.extend(i.id for i in track.items)
    return ids


def next_id(timeline: Timeline, prefix: str) -> str:
    """The next free ID like ``c7`` or ``i3``. IDs are never reused while still in the timeline."""
    pattern = re.compile(rf"^{re.escape(prefix)}(\d+)$")
    highest = 0
    for id_ in all_ids(timeline):
        m = pattern.match(id_)
        if m:
            highest = max(highest, int(m.group(1)))
    return f"{prefix}{highest + 1}"
