"""What you have selected in the dashboard, so Claude can act on "this part".

The dashboard sends its selection whenever it changes; the server keeps the latest
one in memory (it is not part of the timeline and has no undo). Reading resolves it
against the current timeline, so clips or songs removed since are simply left out.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Self

from pydantic import Field, model_validator

from .models import ID_PATTERN, Model, Timeline

MAX_SELECTED = 500


class TimeRange(Model):
    """A stretch of the timeline in seconds."""

    start: float = Field(ge=0)
    end: float = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError(f"range ends ({self.end}) before it starts ({self.start})")
        return self


class Selection(Model):
    clips: list[str] = Field(default_factory=list, max_length=MAX_SELECTED)
    # Music item IDs on soundtracks.
    songs: list[str] = Field(default_factory=list, max_length=MAX_SELECTED)
    range: TimeRange | None = None

    @model_validator(mode="after")
    def _ids(self) -> Self:
        for id_ in [*self.clips, *self.songs]:
            if not re.match(ID_PATTERN, id_):
                raise ValueError(f"{id_!r} is not a clip or song ID")
        return self

    @property
    def empty(self) -> bool:
        return not self.clips and not self.songs and self.range is None


def _r(x: float) -> float:
    return round(x, 2)


def resolve(sel: Selection | None, t: Timeline, names: Mapping[str, str]) -> dict:
    """The selection with what Claude needs to act on it: timeline times and source points."""
    if sel is None or sel.empty:
        return {"selection": None, "message": "Nothing is selected in the dashboard."}
    starts = t.clip_starts()

    def clip_info(clip_id: str) -> dict | None:
        c = t.clip(clip_id)
        if c is None:
            return None
        start = starts[c.id]
        return {
            "id": c.id, "name": names.get(c.source, c.source), "source": c.source,
            "start": _r(start), "end": _r(start + c.duration), "in": _r(c.in_), "out": _r(c.out),
            "setBy": c.set_by,
        }  # fmt: skip

    clips = [info for info in map(clip_info, sel.clips) if info]
    songs = []
    for item_id in sel.songs:
        found = t.music_item(item_id)
        if found is None:
            continue
        track, i = found
        songs.append({
            "id": i.id, "name": names.get(i.source, i.source), "source": i.source, "track": track.id,
            "start": _r(i.start), "end": _r(i.end), "in": _r(i.in_), "out": _r(i.out), "setBy": i.set_by,
        })  # fmt: skip
    out: dict = {"clips": clips, "songs": songs}
    if sel.range is not None:
        a, b = sel.range.start, sel.range.end
        out["range"] = {
            "start": _r(a),
            "end": _r(b),
            # Clips that overlap the range, in timeline order.
            "clips": [c.id for c in t.sequence if starts[c.id] < b and starts[c.id] + c.duration > a],
        }
    if not clips and not songs and sel.range is None:
        return {"selection": None, "message": "What was selected is no longer on the timeline."}
    return {"selection": out}
