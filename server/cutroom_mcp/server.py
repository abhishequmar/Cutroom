"""Cutroom's MCP server: the tools Claude Code edits with.

A thin client. Every tool is one or two HTTP calls to the Cutroom server, which
validates, applies, saves and broadcasts each edit; this process never touches
project files. Edits are sent as ``by: "claude"``, so they are labelled in the
activity feed and refused when they would change something the user set by hand.

Run by Claude Code over stdio (see ``.mcp.json``): ``uv run --project server cutroom-mcp``.
"""

from __future__ import annotations

import functools
import logging
import threading
from collections.abc import Callable
from typing import Annotated, Any, Literal, TypeVar

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, Field

from . import views
from .connection import Connection, CutroomError
from .framing import FORMAT_SIZES, snap_crop

INSTRUCTIONS = """\
Cutroom is a video editor the user watches live in a browser dashboard while you edit.

How to work:
- Start with list_media and get_timeline. Call get_timeline again before each round of edits:
  the user edits by hand too, and their changes show up there and in get_activity.
- Everything is addressed by ID, never by position: media in the bin are v1, v2… (videos) and
  s1, s2… (songs); clips on the timeline are c1…, soundtracks m1…, songs placed on them i1….
- Times: a clip's in/out are seconds inside its source file. The video track has no gaps, so
  a clip's place on the timeline follows from the clips before it. A clip with a speed other
  than 1 lasts (out - in) / speed on the timeline. Songs sit on soundtracks at
  a start time on the timeline; songs on one soundtrack can't overlap; up to 4 soundtracks.
- Crops are fractions (0–1) of the source frame. set_crop fits the frame to the sequence format.
- Several changes that belong together (a first cut, a re-order, re-timing music) go in one
  edit_timeline call: one version, one undo step, all or nothing.
- Anything with setBy "you" was set by the user by hand, including the format. Leave it alone;
  edits that touch it are refused. Pass override=true only when the user asked you to change
  that specific thing.
- If an edit is refused because the open project changed, the user switched projects in the
  dashboard. Nothing was changed: call get_timeline and carry on there, or ask before opening
  the other project again.
- Read analysis before choosing takes: get_analysis gives transcripts, silences and scenes;
  ask for its contact sheet only when you need to see the shots. get_music_analysis gives
  tempo, bars and loud and quiet sections for placing and trimming songs.
- If the user says "this" or "here", call get_selection for what they selected in the dashboard.
- Export with queue_render only when the user says the edit is done; get_renders shows progress
  and the file's path.
"""

Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Override = Annotated[
    bool, Field(description="Change something the user set by hand. Only when the user asked for it.")
]
Seconds = Annotated[float, Field(ge=0)]

F = TypeVar("F", bound=Callable[..., Any])


class Frame(BaseModel):
    """A crop as fractions of the source frame."""

    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    w: float = Field(gt=0, le=1)
    h: float = Field(gt=0, le=1)


class Tracker:
    """The project and timeline version Claude last saw.

    The version shows edits the user made in between. The project goes with every edit,
    so an edit meant for one project is refused if the user has switched to another.
    """

    def __init__(self) -> None:
        self.seen: int | None = None
        self.project: str | None = None
        self._lock = threading.Lock()

    def saw(self, version: int, project: str | None = None) -> None:
        with self._lock:
            if project is not None and project != self.project:
                self.project, self.seen = project, version
                return
            self.seen = version if self.seen is None else max(self.seen, version)

    def opened(self, project: str, version: int) -> None:
        with self._lock:
            self.project, self.seen = project, version

    def stamp(self, body: dict) -> dict:
        if self.project is not None:
            body["project"] = self.project
        return body


def build_server(conn: Connection | None = None) -> MCPServer:
    conn = conn or Connection()
    tracker = Tracker()
    mcp = MCPServer("cutroom", instructions=INSTRUCTIONS, log_level="WARNING")
    mcp._cutroom_tracker = tracker  # type: ignore[attr-defined]  # for tests and scripts

    def tool(fn: F) -> F:
        """Register a tool whose server errors reach Claude as plain sentences."""

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return fn(*args, **kwargs)
            except CutroomError as exc:
                raise ToolError(str(exc)) from exc

        mcp.tool(structured_output=False)(wrapper)
        return fn

    def edit(commands: list[dict], label: str | None = None, extra: dict | None = None) -> str:
        """Send commands as Claude and report what changed, plus any user edits made first."""
        user_changes: list[dict] = []
        if tracker.seen is not None:
            since = conn.get("/activity", since=tracker.seen)["activity"]
            user_changes = [e for e in since if e["who"] == "you"]
        body: dict = {"by": "claude", "commands": commands}
        if label:
            body["label"] = label
        result = conn.post("/commands", tracker.stamp(body))
        tracker.saw(result["entry"]["version"], result.get("project"))
        return views.dumps({**views.change(result, user_changes), **(extra or {})})

    def command(type_: str, override: bool = False, **fields: Any) -> dict:
        cmd = {"type": type_, **{k: v for k, v in fields.items() if v is not None}}
        if override:
            cmd["override"] = True
        return cmd

    def names() -> dict[str, str]:
        return views.media_names(conn.get("/media")["media"])

    # Reading

    @tool
    def list_media() -> str:
        """List every video and song in the bin: length, size or tempo, prep and analysis status, and which timeline items use it."""
        media = conn.get("/media")
        overview = conn.get("/analysis")["media"]
        return views.dumps(views.media_list(media["media"], overview, media["jobs"]))

    @tool
    def get_analysis(
        media: Annotated[
            str | list[str],
            Field(description="Media ID from the bin, such as v3, or several (['v1', 'v4']) to read them in one call."),
        ],
        words: Annotated[bool, Field(description="Include word-by-word timings.")] = False,
        contact_sheet: Annotated[
            bool, Field(description="Also show the contact sheet: numbered frames, one per scene or stretch.")
        ] = False,
    ) -> Any:
        """A video's transcript, speech ranges, silences and scene cuts (seconds in the source). With contact_sheet, the image too; contactSheet.frames lists [seconds, scene] per numbered frame."""
        ids = [media] if isinstance(media, str) else list(dict.fromkeys(media))
        if not ids:
            raise ToolError("Give at least one media ID")
        texts: list[dict] = []
        images: list[Any] = []
        for media_id in ids:
            data = conn.get(f"/media/{media_id}/analysis", words=str(words).lower())
            sheet = data.get("contactSheet")
            if contact_sheet and sheet:
                images.append(Image(data=conn.media_bytes(sheet["url"]), format="jpeg"))
            texts.append(views.analysis(data, contact_sheet))
        text = views.dumps(texts[0] if isinstance(media, str) else {"items": texts})
        return [text, *images] if images else text

    @tool
    def get_music_analysis(
        song: Annotated[str, Field(description="Song media ID from the bin, such as s1.")],
        beats: Annotated[bool, Field(description="Include every beat, not just bar starts.")] = False,
    ) -> str:
        """A song's tempo, bar start times, energy per bar (dB), loudest stretch and quiet sections, for placing and trimming it."""
        return views.dumps(conn.get(f"/media/{song}/analysis", beats=str(beats).lower()))

    @tool
    def get_timeline() -> str:
        """The current edit: format, every clip in order with its timeline start/end and source in/out, clip audio, and each soundtrack with its songs. Call before each round of edits."""
        t = conn.get("/timeline")
        tracker.saw(t["version"], t.get("project"))
        return views.dumps(views.timeline(t, names()))

    @tool
    def get_activity(
        since: Annotated[int | None, Field(ge=0, description="Only versions after this one.")] = None,
    ) -> str:
        """What changed and who did it (you = the user, claude, app), oldest first. Without since, the last 30 entries."""
        entries = conn.get("/activity", since=since)["activity"]
        if since is None:
            entries = entries[-30:]
        if entries:
            tracker.saw(entries[-1]["version"])
        return views.dumps([views.activity_row(e) for e in entries])

    @tool
    def get_selection() -> str:
        """What the user has selected in the dashboard: clips, songs and/or a time range (with the clips it covers)."""
        return views.dumps(conn.get("/selection"))

    # Video

    @tool
    def add_clip(
        source: Annotated[str, Field(description="Video media ID from the bin, such as v3.")],
        in_point: Annotated[float, Field(ge=0, description="Seconds into the source where the clip starts.")] = 0.0,
        out_point: Annotated[
            float | None, Field(gt=0, description="Seconds into the source where it ends; default the end.")
        ] = None,
        after: Annotated[Id | None, Field(description="Clip ID to place it after.")] = None,
        before: Annotated[Id | None, Field(description="Clip ID to place it before.")] = None,
        crop: Frame | None = None,
    ) -> str:
        """Put a clip from the bin on the video track, after or before another clip (default: at the end). Returns its new clip ID in created."""
        return edit([command(
            "add_clip", source=source, **{"in": in_point}, out=out_point, after=after, before=before,
            crop=crop.model_dump() if crop else None,
        )])  # fmt: skip

    @tool
    def move_clip(clip: Id, after: Id | None = None, before: Id | None = None, override: Override = False) -> str:
        """Move a clip to sit right after or right before another clip. Give exactly one of after or before."""
        return edit([command("move_clip", override, clip=clip, after=after, before=before)])

    @tool
    def trim_clip(
        clip: Id,
        in_point: Annotated[float | None, Field(ge=0, description="New start, seconds into the source.")] = None,
        out_point: Annotated[float | None, Field(ge=0, description="New end, seconds into the source.")] = None,
        override: Override = False,
    ) -> str:
        """Set a clip's start and/or end inside its source file. Later clips shift to close the gap."""
        return edit([command("trim_clip", override, clip=clip, **{"in": in_point}, out=out_point)])

    @tool
    def set_crop(
        clip: Id,
        x: Annotated[float | None, Field(ge=0, le=1, description="Left edge; default centred.")] = None,
        y: Annotated[float | None, Field(ge=0, le=1, description="Top edge; default centred.")] = None,
        w: Annotated[float | None, Field(gt=0, le=1, description="Width as a fraction of the source.")] = None,
        h: Annotated[float | None, Field(gt=0, le=1, description="Height as a fraction of the source.")] = None,
        override: Override = False,
    ) -> str:
        """Reframe a clip. Give w or h and the other follows the sequence format's shape; give neither for the largest centred frame of that shape. x and y default to centred and are kept inside the frame."""
        t = conn.get("/timeline")
        target = next((c for c in t["sequence"] if c["id"] == clip), None)
        if target is None:
            raise CutroomError(f"There is no clip {clip!r} on the timeline")
        item = conn.get(f"/media/{target['source']}")
        size = views.display_size(item)
        if size is None:
            raise CutroomError(f"{target['source']} hasn't been read yet, so its frame size isn't known")
        fmt = t["format"]
        crop, note = snap_crop(size, (fmt["width"], fmt["height"]), x, y, w, h)
        return edit([command("set_crop", override, clip=clip, **crop)], extra={"cropNote": note} if note else None)

    @tool
    def set_speed(
        clip: Id,
        speed: Annotated[float, Field(ge=0.1, le=12, description="1 is normal, 0.5 half speed (slow motion), 2 double, up to 12.")],
        override: Override = False,
    ) -> str:
        """Play a clip faster or slower; its length on the timeline changes to match and later clips shift. A clip not at 1× plays without its own sound. For smooth slow motion, use the source fps over the sequence fps as the slowest speed (100 fps footage on a 25 fps sequence: 0.25)."""
        return edit([command("set_speed", override, clip=clip, speed=speed)])

    @tool
    def remove_clip(clip: Id, override: Override = False) -> str:
        """Take a clip off the timeline. Its source stays in the bin."""
        return edit([command("remove_clip", override, clip=clip)])

    @tool
    def set_format(
        aspect: Literal["16:9", "9:16", "1:1", "4:5"],
        width: Annotated[int | None, Field(gt=0, le=16384)] = None,
        height: Annotated[int | None, Field(gt=0, le=16384)] = None,
        fps: Annotated[float | None, Field(gt=0, le=240)] = None,
    ) -> str:
        """Set the output format. Width and height default to 4K-class sizes for the aspect (16:9 is 3840×2160, 9:16 is 2160×3840, 1:1 is 2160×2160, 4:5 is 2160×2700). Every clip's frame is refitted to the new shape, keeping its centre and zoom."""
        dw, dh = FORMAT_SIZES[aspect]
        return edit([command("set_format", aspect=aspect, width=width or dw, height=height or dh, fps=fps)])

    # Music

    @tool
    def add_soundtrack() -> str:
        """Add a music track (up to 4). Returns its ID in created."""
        return edit([command("add_soundtrack")])

    @tool
    def remove_soundtrack(track: Id, override: Override = False) -> str:
        """Remove a soundtrack and every song on it."""
        return edit([command("remove_soundtrack", override, track=track)])

    @tool
    def place_music(
        song: Annotated[str, Field(description="Song media ID from the bin, such as s1.")],
        track: Annotated[Id, Field(description="Soundtrack ID, such as m1. Add one first if there is none.")],
        start: Annotated[float, Field(ge=0, description="Where it starts on the timeline, in seconds.")],
        in_point: Annotated[float, Field(ge=0, description="Seconds into the song to start playing from.")] = 0.0,
        out_point: Annotated[float | None, Field(gt=0, description="Seconds into the song to stop; default its end.")] = None,
        fade_in: Seconds = 0.0,
        fade_out: Seconds = 0.0,
    ) -> str:
        """Put a song on a soundtrack at a time on the timeline. Refused if it would overlap another song on that track. Returns its item ID in created."""
        return edit([command(
            "place_music", source=song, track=track, start=start, **{"in": in_point}, out=out_point,
            fadeIn=fade_in or None, fadeOut=fade_out or None,
        )])  # fmt: skip

    @tool
    def move_music(
        item: Annotated[Id, Field(description="The placed song's ID, such as i2.")],
        track: Annotated[Id | None, Field(description="Soundtrack to move it to.")] = None,
        start: Annotated[float | None, Field(ge=0, description="New start on the timeline, in seconds.")] = None,
        override: Override = False,
    ) -> str:
        """Move a placed song in time and/or to another soundtrack."""
        return edit([command("move_music", override, item=item, track=track, start=start)])

    @tool
    def trim_music(
        item: Id,
        in_point: Annotated[float | None, Field(ge=0, description="Seconds into the song to start from.")] = None,
        out_point: Annotated[float | None, Field(ge=0, description="Seconds into the song to stop at.")] = None,
        fade_in: Annotated[float | None, Field(ge=0)] = None,
        fade_out: Annotated[float | None, Field(ge=0)] = None,
        override: Override = False,
    ) -> str:
        """Set which part of a placed song plays, and its fades. Its start on the timeline stays put."""
        return edit([command(
            "trim_music", override, item=item, **{"in": in_point}, out=out_point, fadeIn=fade_in, fadeOut=fade_out
        )])  # fmt: skip

    @tool
    def set_mix(
        track: Annotated[str, Field(description="A soundtrack ID such as m1, or clipAudio for the clips' own sound.")],
        volume: Annotated[float | None, Field(ge=0, le=1)] = None,
        mute: bool | None = None,
        override: Override = False,
    ) -> str:
        """Set a track's volume (0–1) and/or mute."""
        return edit([command("set_mix", override, track=track, volume=volume, mute=mute)])

    @tool
    def set_ducking(
        track: Id,
        on: bool | None = None,
        amount_db: Annotated[float | None, Field(ge=-60, le=0, description="How far to lower it, e.g. -12.")] = None,
        override: Override = False,
    ) -> str:
        """Lower a soundtrack automatically while someone is speaking in the clip audio."""
        return edit([command("set_ducking", override, track=track, on=on, amountDb=amount_db)])

    @tool
    def remove_music(item: Id, override: Override = False) -> str:
        """Take a placed song off its soundtrack. It stays in the bin."""
        return edit([command("remove_music", override, item=item)])

    # Several edits at once

    @tool
    def edit_timeline(
        commands: Annotated[
            list[dict],
            Field(
                min_length=1,
                max_length=500,
                description=(
                    "Commands applied in order. Each has a type and the server's camelCase fields: "
                    'add_clip {source, in?, out?, after?, before?, crop?}, move_clip {clip, after|before}, '
                    "trim_clip {clip, in?, out?}, set_crop {clip, x, y, w, h}, set_speed {clip, speed}, "
                    "remove_clip {clip}, "
                    "set_format {aspect, width, height, fps?}, add_soundtrack {}, remove_soundtrack {track}, "
                    "place_music {source, track, start, in?, out?, fadeIn?, fadeOut?}, "
                    "move_music {item, track?, start?}, trim_music {item, in?, out?, fadeIn?, fadeOut?}, "
                    "remove_music {item}, set_mix {track, volume?, mute?}, set_ducking {track, on?, amountDb?}. "
                    "Any command may add override: true (only when the user asked). New IDs follow the "
                    "pattern c<n>, m<n>, i<n> after the highest in use, so later commands can refer to them."
                ),
            ),
        ],
        label: Annotated[
            str | None, Field(max_length=200, description="One line for the activity feed, e.g. 'Built a first cut'.")
        ] = None,
    ) -> str:
        """Apply several commands as one version and one undo step: all or nothing. Use it for a first cut, a re-order, or re-timing music after a re-cut."""
        return edit(commands, label)

    @tool
    def undo(override: Override = False) -> str:
        """Undo the latest edit still in the undo history. Refused if it is the user's own edit, unless they asked."""
        return _history("undo", override)

    @tool
    def redo(override: Override = False) -> str:
        """Redo the edit undone most recently."""
        return _history("redo", override)

    def _history(verb: str, override: bool) -> str:
        result = conn.post(f"/{verb}", tracker.stamp({"by": "claude", "override": override}))
        tracker.saw(result["entry"]["version"], result.get("project"))
        return views.dumps(views.change(result, []))

    # Output

    @tool
    def check_frame(
        clip: Id,
        at: Annotated[float | None, Field(ge=0, description="Seconds into the clip; default its middle.")] = None,
        show: Annotated[bool, Field(description="Show the still, not just the numbers.")] = True,
    ) -> Any:
        """Pull one full-resolution still of a clip's crop from the original file, and report how much the export will enlarge it (warning when it will look soft)."""
        data = conn.post("/frame", {"clip": clip, "at": at})
        view_url = data.pop("viewUrl")
        if show:
            return [views.dumps(data), Image(data=conn.media_bytes(view_url), format="jpeg")]
        return views.dumps(data)

    @tool
    def queue_render(
        preset: Annotated[
            Literal["full", "half"] | None,
            Field(description="full: the format's size (3840×2160 for 16:9), the default. half: 1080p-class, a smaller file and somewhat quicker (decoding the originals takes most of the time)."),
        ] = None,
    ) -> str:
        """Add the final export, with the audio mix, to the background queue. Only when the user says the edit is done.

        It exports the timeline as it is now (later edits don't change it) from the original files, and runs once
        nothing else is queued. Check on it with get_renders.
        """
        return views.dumps(views.render(conn.post("/renders", {"by": "claude", "preset": preset})))

    @tool
    def get_renders() -> str:
        """Exports of this project, newest first: status, progress, and the file's path when done."""
        data = conn.get("/renders")
        return views.dumps({"renders": [views.render(r) for r in data["renders"]]})

    @tool
    def cancel_render(render: Annotated[str, Field(pattern=r"^r\d+$", description="Export ID, like r2.")]) -> str:
        """Stop an export that is queued or running. Only when the user asks."""
        return views.dumps(views.render(conn.post(f"/renders/{render}/cancel", {"by": "claude"})))

    # Projects and import

    @tool
    def list_projects() -> str:
        """List the projects and which one is open."""
        return views.dumps(conn.get("/projects"))

    @tool
    def open_project(name: str) -> str:
        """Open a project. The dashboard switches to it."""
        state = conn.post("/projects/open", {"name": name})
        tracker.opened(state["project"], state["timeline"]["version"])
        return views.dumps({"project": state["project"], "version": state["timeline"]["version"], "media": len(state["media"])})

    @tool
    def create_project(
        name: Annotated[str, Field(description="Lowercase letters, digits, - and _.")],
        aspect: Literal["16:9", "9:16", "1:1", "4:5"] | None = None,
    ) -> str:
        """Create a project and open it."""
        body: dict = {"name": name, "by": "claude"}
        if aspect:
            w, h = FORMAT_SIZES[aspect]
            body["format"] = {"aspect": aspect, "width": w, "height": h}
        state = conn.post("/projects", body)
        tracker.opened(state["project"], state["timeline"]["version"])
        return views.dumps({"project": state["project"], "version": state["timeline"]["version"]})

    @tool
    def import_media(
        paths: Annotated[list[str], Field(min_length=1, max_length=500, description="Files and/or folders.")],
        recursive: Annotated[bool, Field(description="Include sub-folders.")] = False,
    ) -> str:
        """Add video and music files to the bin. Proxies and analysis are prepared in the background; list_media shows progress."""
        result = conn.post("/media/import", {"paths": paths, "recursive": recursive})
        return views.dumps({
            "added": [{"id": m["id"], "kind": m["kind"], "name": m["name"]} for m in result["added"]],
            "alreadyInBin": result["alreadyInBin"],
            "skipped": result["skipped"],
        })  # fmt: skip

    return mcp


def main() -> None:
    # Claude Code keeps stderr as the server's log; one line per HTTP call is noise there.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    build_server().run("stdio")


if __name__ == "__main__":
    main()
