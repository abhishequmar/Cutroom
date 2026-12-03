"""Timeline commands: the only way you, Claude and the app change a timeline.

Each command is a Pydantic model with a ``type`` tag. ``run(timeline, command, by)``
edits the timeline in place and returns a plain-English label for the activity feed.
Commands address clips, songs and tracks by ID, never by position.

These functions don't save anything; ``Editor`` runs them through the store, which
re-validates the whole timeline (crops, overlaps, track count) before saving.

Claude leaves anything you set by hand alone: a command from ``claude`` that
touches something with ``setBy: "you"`` is refused unless it says ``override: true``,
which Claude sends only when you asked for that change.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import PurePath
from typing import Annotated, Literal, Self, Union

from pydantic import Field, TypeAdapter, model_validator

from . import framing
from .media.analysis import speech_in
from .media.probe import MediaKind
from .models import (
    ID_PATTERN,
    MAX_SOUNDTRACKS,
    MAX_SPEED,
    MIN_SPEED,
    Aspect,
    Clip,
    Crop,
    Duck,
    Format,
    Model,
    MusicItem,
    Soundtrack,
    Timeline,
    Who,
    next_id,
)
from .store import StoreError

Id = Annotated[str, Field(pattern=ID_PATTERN)]
Seconds = Annotated[float, Field(ge=0)]
CLIP_AUDIO = "clipAudio"


class CommandError(StoreError):
    """A command that can't be applied, with a message fit for the activity feed."""


# The media bin as commands see it: media ID -> (kind, duration or None, display name,
# frame size as shown (after rotation) or None).
Media = Mapping[str, tuple[MediaKind, float | None, str, tuple[int, int] | None]]


class _NoMedia(dict):
    """Stands in when no bin is given: sources go unchecked."""


class Command(Model):
    # Set by Claude only when you asked it to change something you set by hand.
    override: bool = False


# Video


class AddClip(Command):
    """Put a clip from the bin on the video track, after or before another clip (default: at the end)."""

    type: Literal["add_clip"]
    # A video's media ID from the bin, such as "v3".
    source: str = Field(min_length=1)
    in_: Seconds = Field(0.0, alias="in")
    # Defaults to the end of the source.
    out: float | None = Field(None, gt=0)
    after: Id | None = None
    before: Id | None = None
    crop: Crop | None = None

    @model_validator(mode="after")
    def _one_place(self) -> Self:
        if self.after is not None and self.before is not None:
            raise ValueError("give after or before, not both")
        return self


class MoveClip(Command):
    """Move a clip to sit after or before another clip."""

    type: Literal["move_clip"]
    clip: Id
    after: Id | None = None
    before: Id | None = None

    @model_validator(mode="after")
    def _one_place(self) -> Self:
        if (self.after is None) == (self.before is None):
            raise ValueError("give exactly one of after or before")
        return self


class TrimClip(Command):
    """Set a clip's in and/or out point inside its source file."""

    type: Literal["trim_clip"]
    clip: Id
    in_: Seconds | None = Field(None, alias="in")
    out: Seconds | None = None

    @model_validator(mode="after")
    def _something(self) -> Self:
        if self.in_ is None and self.out is None:
            raise ValueError("give in, out or both")
        return self


class SetCrop(Command):
    """Set a clip's frame as fractions of the source frame. 0, 0, 1, 1 is the full frame."""

    type: Literal["set_crop"]
    clip: Id
    x: float
    y: float
    w: float
    h: float


class SetSpeed(Command):
    """Play a clip faster or slower. 0.5 is half speed (slow motion); the clip lasts twice as long."""

    type: Literal["set_speed"]
    clip: Id
    speed: float = Field(ge=MIN_SPEED, le=MAX_SPEED)


class RemoveClip(Command):
    """Take a clip off the video track. The source stays in the bin."""

    type: Literal["remove_clip"]
    clip: Id


class SetFormat(Command):
    """Set the output format of the sequence."""

    type: Literal["set_format"]
    aspect: Aspect
    width: int
    height: int
    fps: float | None = None


# Music


class AddSoundtrack(Command):
    type: Literal["add_soundtrack"]


class RemoveSoundtrack(Command):
    type: Literal["remove_soundtrack"]
    track: Id


class PlaceMusic(Command):
    """Put a song on a soundtrack at ``start`` seconds on the timeline."""

    type: Literal["place_music"]
    # A song's media ID from the bin, such as "s1".
    source: str = Field(min_length=1)
    track: Id
    start: Seconds
    in_: Seconds = Field(0.0, alias="in")
    # Defaults to the end of the song.
    out: float | None = Field(None, gt=0)
    fade_in: Seconds = 0.0
    fade_out: Seconds = 0.0


class MoveMusic(Command):
    """Move a song in time, to another soundtrack, or both."""

    type: Literal["move_music"]
    item: Id
    track: Id | None = None
    start: Seconds | None = None

    @model_validator(mode="after")
    def _something(self) -> Self:
        if self.track is None and self.start is None:
            raise ValueError("give track, start or both")
        return self


class TrimMusic(Command):
    """Set which part of a song plays, and its fades. Its start on the timeline stays put."""

    type: Literal["trim_music"]
    item: Id
    in_: Seconds | None = Field(None, alias="in")
    out: Seconds | None = None
    fade_in: Seconds | None = None
    fade_out: Seconds | None = None

    @model_validator(mode="after")
    def _something(self) -> Self:
        if all(v is None for v in (self.in_, self.out, self.fade_in, self.fade_out)):
            raise ValueError("give in, out, fadeIn or fadeOut")
        return self


class RemoveMusic(Command):
    type: Literal["remove_music"]
    item: Id


class SetMix(Command):
    """Set a track's volume and/or mute. ``track`` is a soundtrack ID or ``clipAudio``."""

    type: Literal["set_mix"]
    track: Id
    volume: float | None = Field(None, ge=0, le=1)
    mute: bool | None = None

    @model_validator(mode="after")
    def _something(self) -> Self:
        if self.volume is None and self.mute is None:
            raise ValueError("give volume, mute or both")
        return self


class SetDucking(Command):
    """Lower a soundtrack while someone in the clip audio is speaking."""

    type: Literal["set_ducking"]
    track: Id
    on: bool | None = None
    amount_db: float | None = Field(None, ge=-60, le=0)

    @model_validator(mode="after")
    def _something(self) -> Self:
        if self.on is None and self.amount_db is None:
            raise ValueError("give on, amountDb or both")
        return self


AnyCommand = Annotated[
    Union[
        AddClip,
        MoveClip,
        TrimClip,
        SetCrop,
        SetSpeed,
        RemoveClip,
        SetFormat,
        AddSoundtrack,
        RemoveSoundtrack,
        PlaceMusic,
        MoveMusic,
        TrimMusic,
        RemoveMusic,
        SetMix,
        SetDucking,
    ],
    Field(discriminator="type"),
]

command_adapter: TypeAdapter[AnyCommand] = TypeAdapter(AnyCommand)


def parse(data: dict) -> AnyCommand:
    return command_adapter.validate_python(data)


# Applying


def run(t: Timeline, cmd: AnyCommand, by: Who, media: Media | None = None) -> str:
    """Apply one command to ``t`` in place and return its activity label.

    With ``media`` (the bin, by ID), sources are checked: they must exist, be the
    right kind, and in/out points must fall inside the file. Without it (pure tests)
    any source string is accepted.
    """
    handler = _HANDLERS[type(cmd)]
    return handler(t, cmd, by, media if media is not None else _NoMedia())


def _secs(x: float) -> str:
    return f"{x:.2f}".rstrip("0").rstrip(".") + "s"


def _clip_name(c: Clip, media: Media) -> str:
    return f"{_source_name(c.source, media)} ({c.id})"


def _song_name(i: MusicItem, media: Media) -> str:
    return f"{_source_name(i.source, media)} ({i.id})"


def _source_name(source: str, media: Media) -> str:
    fact = media.get(source)
    return fact[2] if fact else PurePath(source).stem


def _source(media: Media, source: str, kind: MediaKind) -> float | None:
    """Check a source against the bin and return its duration (None when unchecked)."""
    if isinstance(media, _NoMedia):
        return None
    fact = media.get(source)
    noun = "video" if kind == "video" else "song"
    if fact is None:
        raise CommandError(f"There is no {noun} {source!r} in the media bin")
    if fact[0] != kind:
        raise CommandError(f"{source} is a {'song' if fact[0] == 'song' else 'video'}, not a {noun}")
    return fact[1]


def _within(what: str, in_: float, out: float, duration: float | None) -> None:
    if duration is not None and out > duration + 1e-3:
        raise CommandError(f"{what} is only {_secs(duration)} long, so it can't end at {_secs(out)}")
    if out <= in_:
        raise CommandError(f"{what} would end ({_secs(out)}) before it starts ({_secs(in_)})")


def _guard(set_by: Who | None, by: Who, override: bool, what: str) -> None:
    if by == "claude" and set_by == "you" and not override:
        raise CommandError(
            f"You set {what} by hand, so Claude leaves it alone. "
            "Send override: true only if the user asked for this change."
        )


def _clip(t: Timeline, clip_id: str) -> Clip:
    c = t.clip(clip_id)
    if c is None:
        raise CommandError(f"There is no clip {clip_id!r} on the timeline")
    return c


def _track(t: Timeline, track_id: str) -> Soundtrack:
    track = t.soundtrack(track_id)
    if track is None:
        raise CommandError(f"There is no soundtrack {track_id!r}")
    return track


def _item(t: Timeline, item_id: str) -> tuple[Soundtrack, MusicItem]:
    found = t.music_item(item_id)
    if found is None:
        raise CommandError(f"There is no song {item_id!r} on any soundtrack")
    return found


def _index(t: Timeline, clip_id: str) -> int:
    return next(i for i, c in enumerate(t.sequence) if c.id == clip_id)


def _insert_at(t: Timeline, after: str | None, before: str | None) -> int:
    if after is not None:
        return _index(t, _clip(t, after).id) + 1
    if before is not None:
        return _index(t, _clip(t, before).id)
    return len(t.sequence)


def _check_free(track: Soundtrack, item: MusicItem, media: Media) -> None:
    """Refuse a song that would overlap another on the same soundtrack."""
    for other in track.items:
        if other.id == item.id:
            continue
        if item.start < other.end - 1e-6 and other.start < item.end - 1e-6:
            raise CommandError(
                f"{_song_name(item, media)} would overlap {_song_name(other, media)} on {track.id}, "
                f"which runs {_secs(other.start)}–{_secs(other.end)}"
            )


def _add_clip(t: Timeline, cmd: AddClip, by: Who, media: Media) -> str:
    at = _insert_at(t, cmd.after, cmd.before)
    duration = _source(media, cmd.source, "video")
    out = cmd.out if cmd.out is not None else duration
    if out is None:
        raise CommandError("Give an out point: the length of this source isn't known")
    _within(_source_name(cmd.source, media), cmd.in_, out, duration)
    clip = Clip(
        id=next_id(t, "c"),
        source=cmd.source,
        in_=cmd.in_,
        out=out,
        crop=cmd.crop or _fitting_crop(t, media, cmd.source),
        set_by=by,
    )
    t.sequence.insert(at, clip)
    if cmd.after is not None:
        where = f"after {cmd.after}"
    elif cmd.before is not None:
        where = f"before {cmd.before}"
    else:
        where = "at the end"
    return f"Added {_clip_name(clip, media)} {where}"


def _move_clip(t: Timeline, cmd: MoveClip, by: Who, media: Media) -> str:
    clip = _clip(t, cmd.clip)
    _guard(clip.set_by, by, cmd.override, _clip_name(clip, media))
    anchor = cmd.after or cmd.before
    if anchor == clip.id:
        raise CommandError(f"Can't move {clip.id} relative to itself")
    t.sequence.remove(clip)
    t.sequence.insert(_insert_at(t, cmd.after, cmd.before), clip)
    clip.set_by = by
    return f"Moved {_clip_name(clip, media)} {'after' if cmd.after else 'before'} {anchor}"


def _trim_clip(t: Timeline, cmd: TrimClip, by: Who, media: Media) -> str:
    clip = _clip(t, cmd.clip)
    _guard(clip.set_by, by, cmd.override, _clip_name(clip, media))
    new_in = clip.in_ if cmd.in_ is None else cmd.in_
    new_out = clip.out if cmd.out is None else cmd.out
    duration = media.get(clip.source, (None, None, "", None))[1]
    _within(_clip_name(clip, media), new_in, new_out, duration)
    clip.in_, clip.out = new_in, new_out
    clip.set_by = by
    return f"Trimmed {_clip_name(clip, media)} to {_secs(new_in)}–{_secs(new_out)} of the source"


def _set_crop(t: Timeline, cmd: SetCrop, by: Who, media: Media) -> str:
    clip = _clip(t, cmd.clip)
    _guard(clip.set_by, by, cmd.override, _clip_name(clip, media))
    try:
        crop = Crop(x=cmd.x, y=cmd.y, w=cmd.w, h=cmd.h)
    except ValueError as exc:
        raise CommandError(f"Can't frame {clip.id} like that: {_first_error(exc)}") from exc
    clip.crop = crop
    clip.set_by = by
    if crop == Crop():
        return f"Reset the frame of {_clip_name(clip, media)}"
    return f"Reframed {_clip_name(clip, media)} to {round(crop.w * 100)}% × {round(crop.h * 100)}% of the shot"


def speed_text(speed: float) -> str:
    return f"{speed:.3f}".rstrip("0").rstrip(".") + "×"


def _set_speed(t: Timeline, cmd: SetSpeed, by: Who, media: Media) -> str:
    clip = _clip(t, cmd.clip)
    _guard(clip.set_by, by, cmd.override, _clip_name(clip, media))
    clip.speed = round(cmd.speed, 4)
    clip.set_by = by
    if not clip.retimed:
        return f"Set {_clip_name(clip, media)} back to normal speed ({_secs(clip.duration)})"
    kind = "slow motion" if clip.speed < 1 else "fast motion"
    return f"Set {_clip_name(clip, media)} to {speed_text(clip.speed)} {kind}, now {_secs(clip.duration)} long"


def _remove_clip(t: Timeline, cmd: RemoveClip, by: Who, media: Media) -> str:
    clip = _clip(t, cmd.clip)
    _guard(clip.set_by, by, cmd.override, _clip_name(clip, media))
    t.sequence.remove(clip)
    return f"Removed {_clip_name(clip, media)} from the timeline"


def _size(media: Media, source: str) -> tuple[int, int] | None:
    fact = media.get(source)
    return fact[3] if fact else None


def _fitting_crop(t: Timeline, media: Media, source: str) -> Crop:
    """The largest centred frame of the sequence's shape (the whole shot when its size isn't known)."""
    size = _size(media, source)
    if size is None:
        return Crop()
    return Crop(**framing.full_crop(size, (t.format.width, t.format.height)))


def _set_format(t: Timeline, cmd: SetFormat, by: Who, media: Media) -> str:
    _guard(t.format.set_by, by, cmd.override, "the format")
    old = (t.format.width, t.format.height)
    try:
        t.format = Format(
            aspect=cmd.aspect,
            width=cmd.width,
            height=cmd.height,
            fps=t.format.fps if cmd.fps is None else cmd.fps,
            set_by=by,
        )
    except ValueError as exc:
        raise CommandError(f"Can't use that format: {_first_error(exc)}") from exc
    f = t.format
    new = (f.width, f.height)
    # Every frame follows the new shape, keeping its centre and zoom. Clips you framed
    # by hand keep their setBy: this follows your frame rather than replacing it.
    refitted = 0
    if not framing.same_shape(old, new):
        for clip in t.sequence:
            size = _size(media, clip.source)
            if size is None:
                continue
            clip.crop = Crop(**framing.refit(size, clip.crop.model_dump(), old, new))
            refitted += 1
    label = f"Set the format to {f.aspect}, {f.width}×{f.height} at {f.fps:g} fps"
    if refitted:
        label += f" and refitted {refitted} frame{'s' if refitted != 1 else ''} to it"
    return label


def _add_soundtrack(t: Timeline, cmd: AddSoundtrack, by: Who, media: Media) -> str:
    if len(t.audio.soundtracks) >= MAX_SOUNDTRACKS:
        raise CommandError(f"There are already {MAX_SOUNDTRACKS} soundtracks, the most a timeline can have")
    track = Soundtrack(id=next_id(t, "m"), set_by=by)
    t.audio.soundtracks.append(track)
    return f"Added soundtrack {track.id}"


def _remove_soundtrack(t: Timeline, cmd: RemoveSoundtrack, by: Who, media: Media) -> str:
    track = _track(t, cmd.track)
    _guard(track.set_by, by, cmd.override, f"soundtrack {track.id}")
    for item in track.items:
        _guard(item.set_by, by, cmd.override, f"{_song_name(item, media)} on {track.id}")
    t.audio.soundtracks.remove(track)
    n = len(track.items)
    songs = f" and its {n} song{'s' if n != 1 else ''}" if n else ""
    return f"Removed soundtrack {track.id}{songs}"


def _place_music(t: Timeline, cmd: PlaceMusic, by: Who, media: Media) -> str:
    track = _track(t, cmd.track)
    duration = _source(media, cmd.source, "song")
    out = cmd.out if cmd.out is not None else duration
    if out is None:
        raise CommandError("Give an out point: the length of this song isn't known")
    _within(_source_name(cmd.source, media), cmd.in_, out, duration)
    try:
        item = MusicItem(
            id=next_id(t, "i"),
            source=cmd.source,
            start=cmd.start,
            in_=cmd.in_,
            out=out,
            fade_in=cmd.fade_in,
            fade_out=cmd.fade_out,
            set_by=by,
        )
    except ValueError as exc:
        raise CommandError(f"Can't place that song: {_first_error(exc)}") from exc
    _check_free(track, item, media)
    track.items.append(item)
    track.items.sort(key=lambda i: i.start)
    return f"Placed {_song_name(item, media)} on {track.id} at {_secs(item.start)}"


def _move_music(t: Timeline, cmd: MoveMusic, by: Who, media: Media) -> str:
    source_track, item = _item(t, cmd.item)
    _guard(item.set_by, by, cmd.override, _song_name(item, media))
    target = source_track if cmd.track is None else _track(t, cmd.track)
    if cmd.start is not None:
        item.start = cmd.start
    _check_free(target, item, media)
    if target is not source_track:
        source_track.items.remove(item)
        target.items.append(item)
    target.items.sort(key=lambda i: i.start)
    item.set_by = by
    where = f"to {target.id} at" if target is not source_track else "to"
    return f"Moved {_song_name(item, media)} {where} {_secs(item.start)}"


def _trim_music(t: Timeline, cmd: TrimMusic, by: Who, media: Media) -> str:
    track, item = _item(t, cmd.item)
    _guard(item.set_by, by, cmd.override, _song_name(item, media))
    try:
        trimmed = MusicItem.model_validate(
            {
                **item.model_dump(),
                **{
                    k: v
                    for k, v in {
                        "in_": cmd.in_,
                        "out": cmd.out,
                        "fade_in": cmd.fade_in,
                        "fade_out": cmd.fade_out,
                    }.items()
                    if v is not None
                },
                "set_by": by,
            }
        )
    except ValueError as exc:
        raise CommandError(f"Can't trim {_song_name(item, media)} like that: {_first_error(exc)}") from exc
    _within(_song_name(item, media), trimmed.in_, trimmed.out, media.get(item.source, (None, None, "", None))[1])
    _check_free(track, trimmed, media)
    track.items[track.items.index(item)] = trimmed
    parts = []
    if cmd.in_ is not None or cmd.out is not None:
        parts.append(f"to {_secs(trimmed.in_)}–{_secs(trimmed.out)} of the song")
    if cmd.fade_in is not None or cmd.fade_out is not None:
        parts.append(f"with fades of {_secs(trimmed.fade_in)} in and {_secs(trimmed.fade_out)} out")
    return f"Trimmed {_song_name(trimmed, media)} {' '.join(parts)}"


def _remove_music(t: Timeline, cmd: RemoveMusic, by: Who, media: Media) -> str:
    track, item = _item(t, cmd.item)
    _guard(item.set_by, by, cmd.override, _song_name(item, media))
    track.items.remove(item)
    return f"Removed {_song_name(item, media)} from {track.id}"


def _set_mix(t: Timeline, cmd: SetMix, by: Who, media: Media) -> str:
    if cmd.track == CLIP_AUDIO:
        mix, name = t.audio.clip_audio, "clip audio"
    else:
        mix = _track(t, cmd.track)
        name = f"soundtrack {mix.id}"
    _guard(mix.set_by, by, cmd.override, name)
    parts = []
    if cmd.volume is not None:
        mix.volume = cmd.volume
        parts.append(f"set {name} to {round(cmd.volume * 100)}%")
    if cmd.mute is not None:
        mix.mute = cmd.mute
        parts.append(f"{'muted' if cmd.mute else 'unmuted'} {name}")
    mix.set_by = by
    text = " and ".join(parts)
    return text[0].upper() + text[1:]


def _set_ducking(t: Timeline, cmd: SetDucking, by: Who, media: Media) -> str:
    track = _track(t, cmd.track)
    _guard(track.set_by, by, cmd.override, f"soundtrack {track.id}")
    track.duck = Duck(
        on=track.duck.on if cmd.on is None else cmd.on,
        amount_db=track.duck.amount_db if cmd.amount_db is None else cmd.amount_db,
    )
    track.set_by = by
    if not track.duck.on:
        return f"Turned off ducking on {track.id}"
    return f"Set {track.id} to duck {track.duck.amount_db:g} dB under speech"


def _first_error(exc: ValueError) -> str:
    errors = getattr(exc, "errors", None)
    if callable(errors):
        msgs = [e["msg"].removeprefix("Value error, ") for e in errors()]
        return "; ".join(msgs)
    return str(exc)


_HANDLERS: dict[type, Callable[[Timeline, object, Who, Media], str]] = {
    AddClip: _add_clip,
    MoveClip: _move_clip,
    TrimClip: _trim_clip,
    SetCrop: _set_crop,
    SetSpeed: _set_speed,
    RemoveClip: _remove_clip,
    SetFormat: _set_format,
    AddSoundtrack: _add_soundtrack,
    RemoveSoundtrack: _remove_soundtrack,
    PlaceMusic: _place_music,
    MoveMusic: _move_music,
    TrimMusic: _trim_music,
    RemoveMusic: _remove_music,
    SetMix: _set_mix,
    SetDucking: _set_ducking,
}  # type: ignore[dict-item]


def run_all(t: Timeline, cmds: list[AnyCommand], by: Who, media: Media | None = None) -> list[str]:
    """Apply several commands in order. If one fails, the caller discards the whole draft."""
    labels = []
    for n, cmd in enumerate(cmds, start=1):
        try:
            labels.append(run(t, cmd, by, media))
        except CommandError as exc:
            if len(cmds) == 1:
                raise
            raise CommandError(f"Step {n} ({cmd.type}): {exc}") from exc
    return labels


def summarise(labels: list[str], label: str | None = None) -> str:
    """One activity line for a group of commands."""
    if label:
        return label
    if len(labels) == 1:
        return labels[0]
    return f"{labels[0]}, and {len(labels) - 1} more edit{'s' if len(labels) > 2 else ''}"


def mark_speech(t: Timeline, speech: Mapping[str, Sequence[tuple[float, float]]]) -> list[str]:
    """Set each clip's ``speech`` flag from its source's analysis; return the clips that changed.

    Clips whose source isn't analysed yet keep their flag. Ducking reads this flag.
    """
    changed = []
    for clip in t.sequence:
        ranges = speech.get(clip.source)
        if ranges is None:
            continue
        talking = speech_in(ranges, clip.in_, clip.out)
        if clip.speech != talking:
            clip.speech = talking
            changed.append(clip.id)
    return changed
