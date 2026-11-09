"""The MCP server: tools reach the real FastAPI app over HTTP and come back as plain results."""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp import Client as MCPClient

from cutroom.app import create_app
from cutroom.media import ffmpeg
from cutroom.media.probe import MediaInfo
from cutroom.models import Crop, Format, Timeline
from cutroom.selection import Selection, TimeRange, resolve
from cutroom.stills import is_still_name, report, source_time
from cutroom.models import Clip
from cutroom_mcp.connection import NOT_RUNNING, Connection, CutroomError
from cutroom_mcp.framing import snap_crop
from cutroom_mcp.server import build_server

TOKEN = "test-token-123"
BASE = "http://127.0.0.1:8765"
H = {"X-Cutroom-Token": TOKEN}
TOOLS_FOUND = ffmpeg.find_tools()


def _add_media(client: TestClient, path: Path, info: MediaInfo) -> str:
    library = client.app.state.editor.library  # type: ignore[attr-defined]
    (item,), _ = library.add([path])
    library.update(item.id, info=info, status="ready")
    return item.id


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(TOKEN, 8765, projects_dir=tmp_path / "projects", tools=TOOLS_FOUND)
    with TestClient(app, base_url=BASE) as c:
        assert c.post("/api/projects", json={"name": "trip"}, headers=H).status_code == 201
        footage = tmp_path / "footage"
        footage.mkdir()
        for name in ("Beach.mp4", "Market.mp4", "Song.mp3"):
            (footage / name).write_bytes(b"stand-in")
        _add_media(c, footage / "Beach.mp4", MediaInfo(kind="video", duration=10, width=3840, height=2160, fps=25))
        _add_media(c, footage / "Market.mp4", MediaInfo(kind="video", duration=8, width=3840, height=2160, fps=25))
        _add_media(c, footage / "Song.mp3", MediaInfo(kind="song", duration=120))
        yield c


class Tools:
    """Call MCP tools the way Claude Code does, and decode the JSON they return."""

    def __init__(self, client: TestClient) -> None:
        self.server = build_server(Connection(client=client, token=TOKEN))

    def raw(self, tool: str, /, **args: Any):
        async def go():
            async with MCPClient(self.server) as session:
                return await session.call_tool(tool, args)

        return asyncio.run(go())

    def __call__(self, tool: str, /, **args: Any) -> Any:
        result = self.raw(tool, **args)
        assert not result.is_error, result.content[0].text
        return json.loads(result.content[0].text)

    def error(self, tool: str, /, **args: Any) -> str:
        result = self.raw(tool, **args)
        assert result.is_error
        return result.content[0].text


@pytest.fixture
def tools(client: TestClient) -> Tools:
    return Tools(client)


def test_every_blueprint_tool_is_there(tools: Tools) -> None:
    names = {t.name for t in asyncio.run(tools.server.list_tools())}
    blueprint = {
        "list_media", "get_analysis", "get_music_analysis", "get_timeline", "get_activity", "get_selection",
        "add_clip", "move_clip", "trim_clip", "set_crop", "remove_clip",
        "add_soundtrack", "place_music", "move_music", "trim_music", "set_mix", "set_ducking", "remove_music",
        "check_frame", "queue_render",
    }  # fmt: skip
    assert blueprint <= names
    assert {"edit_timeline", "undo", "redo", "import_media"} <= names


def test_list_media(tools: Tools) -> None:
    media = tools("list_media")
    assert [v["id"] for v in media["videos"]] == ["v1", "v2"]
    # What every video shares is said once.
    assert media["allVideos"] == {"size": "3840x2160", "fps": 25, "sound": False, "prep": "ready", "analysis": "waiting"}
    assert media["videos"][0] == {"id": "v1", "name": "Beach.mp4", "duration": 10}
    assert media["songs"][0] == {"id": "s1", "name": "Song.mp3", "duration": 120, "prep": "ready", "analysis": "waiting"}
    assert "allSongs" not in media  # one song: nothing to factor out


def test_add_clip_reports_its_id_and_shows_on_the_timeline(tools: Tools, client: TestClient) -> None:
    first = tools("add_clip", source="v1", in_point=1, out_point=4)
    assert first["created"] == ["c1"]
    assert first["did"] == "Added Beach (c1) at the end"
    tools("add_clip", source="v2", out_point=2, before="c1")
    t = tools("get_timeline")
    assert [(c["id"], c["start"], c["end"]) for c in t["sequence"]] == [("c2", 0, 2), ("c1", 2, 5)]
    assert t["sequence"][0]["name"] == "Market.mp4"
    assert t["duration"] == 5
    last = client.get("/api/activity", headers=H).json()["activity"][-1]
    assert last["who"] == "claude"


def test_edit_timeline_is_one_undo_step(tools: Tools, client: TestClient) -> None:
    result = tools(
        "edit_timeline",
        commands=[
            {"type": "add_clip", "source": "v1", "out": 3},
            {"type": "add_clip", "source": "v2", "in": 2, "out": 5},
            {"type": "add_soundtrack"},
            {"type": "place_music", "source": "s1", "track": "m1", "start": 0, "out": 6, "fadeOut": 1},
        ],
        label="Built a first cut",
    )
    assert result["did"] == "Built a first cut"
    assert result["created"] == ["c1", "c2", "m1", "i1"]
    assert len(result["details"]) == 4
    undone = tools("undo")
    assert undone["duration"] == 0
    assert client.get("/api/timeline", headers=H).json()["sequence"] == []


def test_a_refused_edit_changes_nothing(tools: Tools) -> None:
    tools("add_clip", source="v1", out_point=3)
    message = tools.error(
        "edit_timeline",
        commands=[{"type": "trim_clip", "clip": "c1", "out": 2}, {"type": "move_clip", "clip": "c1", "after": "c9"}],
    )
    assert "Step 2" in message and "c9" in message
    assert tools("get_timeline")["sequence"][0]["out"] == 3


def test_claude_leaves_your_edits_alone(tools: Tools, client: TestClient) -> None:
    tools("add_clip", source="v1", out_point=6)
    client.post("/api/commands", json={"by": "you", "commands": [{"type": "trim_clip", "clip": "c1", "in": 1}]}, headers=H)
    message = tools.error("trim_clip", clip="c1", out_point=5)
    assert "by hand" in message
    assert tools("trim_clip", clip="c1", out_point=5, override=True)["version"] > 0
    # Undoing your edit is refused the same way.
    client.post("/api/commands", json={"by": "you", "commands": [{"type": "trim_clip", "clip": "c1", "in": 2}]}, headers=H)
    assert "your own edit" in tools.error("undo")


def test_user_edits_since_claude_last_looked_are_reported(tools: Tools, client: TestClient) -> None:
    tools("add_clip", source="v1", out_point=6)
    tools("add_clip", source="v2", out_point=4)
    tools("get_timeline")
    client.post("/api/commands", json={"by": "you", "commands": [{"type": "move_clip", "clip": "c2", "before": "c1"}]}, headers=H)
    result = tools("set_mix", track="clipAudio", volume=0.5)
    assert [e["did"] for e in result["userChangedFirst"]] == ["Moved Market (c2) before c1"]
    assert "get_timeline" in result["note"]
    # Reported once.
    assert "userChangedFirst" not in tools("set_mix", track="clipAudio", volume=0.6)


def test_music_tools(tools: Tools) -> None:
    tools("add_soundtrack")
    placed = tools("place_music", song="s1", track="m1", start=2, in_point=10, out_point=40, fade_in=1)
    assert placed["created"] == ["i1"]
    assert "overlap" in tools.error("place_music", song="s1", track="m1", start=20)
    tools("move_music", item="i1", start=0)
    tools("trim_music", item="i1", out_point=30)
    tools("set_ducking", track="m1", on=True, amount_db=-15)
    t = tools("get_timeline")
    track = t["soundtracks"][0]
    assert track["duck"] == {"on": True, "amountDb": -15}
    assert track["items"][0] | {} == {
        "id": "i1", "name": "Song.mp3", "source": "s1", "start": 0, "end": 20, "in": 10, "out": 30,
        "fadeIn": 1, "setBy": "claude",
    }  # fmt: skip
    tools("remove_music", item="i1")
    assert tools("get_timeline")["soundtracks"][0]["items"] == []


def test_set_crop_fits_the_format(tools: Tools) -> None:
    tools("add_clip", source="v1", out_point=4)
    tools("set_format", aspect="9:16")
    tools("set_crop", clip="c1")
    crop = tools("get_timeline")["sequence"][0]["crop"]
    # A 9:16 slice of a 16:9 shot: full height, 0.5625² of the width, centred.
    assert crop == {"x": 0.3418, "y": 0.0, "w": 0.3164, "h": 1.0}
    result = tools("set_crop", clip="c1", x=0.9, w=0.25)
    assert "moved" in result["cropNote"]
    assert tools("get_timeline")["sequence"][0]["crop"]["x"] == 0.75


def test_get_selection(tools: Tools, client: TestClient) -> None:
    assert tools("get_selection")["selection"] is None
    tools("add_clip", source="v1", out_point=4)
    tools("add_clip", source="v2", out_point=4)
    res = client.put("/api/selection", json={"clips": ["c2"], "range": {"start": 3, "end": 5}}, headers=H)
    assert res.status_code == 200
    sel = tools("get_selection")["selection"]
    assert sel["clips"][0] | {} == {
        "id": "c2", "name": "Market", "source": "v2", "start": 4, "end": 8, "in": 0, "out": 4, "setBy": "claude",
    }  # fmt: skip
    assert sel["range"] == {"start": 3, "end": 5, "clips": ["c1", "c2"]}
    assert client.put("/api/selection", json={"range": {"start": 5, "end": 3}}, headers=H).status_code == 422


def test_analysis_not_ready_yet(tools: Tools) -> None:
    data = tools("get_analysis", media="v1")
    assert data["status"] == "waiting" and data["message"]
    assert "no media" in tools.error("get_analysis", media="v9")


def test_analysis_of_several_clips_in_one_call(tools: Tools) -> None:
    data = tools("get_analysis", media=["v1", "v2", "v1"])
    assert [i["id"] for i in data["items"]] == ["v1", "v2"]


def test_contact_sheet_is_one_line_until_asked_for() -> None:
    from cutroom_mcp import views

    data = {"id": "v1", "contactSheet": {"path": "C:/x/contact.jpg", "url": "/media/t/v1/contact.jpg", "columns": 4,
                                         "frames": [[0.5, 1], [3.0, 2]]}}  # fmt: skip
    assert views.analysis(dict(data), False)["contactSheet"] == "2 frames; pass contact_sheet=true to see them"
    assert views.analysis(dict(data), True)["contactSheet"] == {"columns": 4, "frames": [[0.5, 1], [3.0, 2]]}


def test_edits_after_the_user_switched_projects_are_refused(tools: Tools, client: TestClient) -> None:
    tools("get_timeline")
    tools("add_clip", source="v1", out_point=3)
    client.post("/api/projects", json={"name": "reel"}, headers=H)  # the user switches in the dashboard
    error = tools.error("add_clip", source="v1", out_point=3)
    assert "now 'reel', not 'trip'" in error
    assert "now 'reel'" in tools.error("undo")
    tools("get_timeline")  # Claude reads the open project, then carries on there
    assert "no video 'v1'" in tools.error("add_clip", source="v1", out_point=3)  # reel's bin is empty: refused by reel


def test_claude_leaves_your_format(tools: Tools, client: TestClient) -> None:
    client.post("/api/commands", json={"by": "you", "commands": [
        {"type": "set_format", "aspect": "9:16", "width": 2160, "height": 3840}]}, headers=H)  # fmt: skip
    assert "You set the format by hand" in tools.error("set_format", aspect="16:9")


def test_queue_render_needs_clips(tools: Tools) -> None:
    assert "no clips" in tools.error("queue_render")


def test_queue_render_queues_the_current_version(tools: Tools, client: TestClient) -> None:
    tools("add_clip", source="v1", in_point=1, out_point=4)
    queued = tools("queue_render", preset="half")
    assert queued["id"] == "r1" and queued["version"] == 1
    assert queued["size"] == "1920x1080" and queued["duration"] == 3
    renders = tools("get_renders")["renders"]
    assert [r["id"] for r in renders] == ["r1"]
    assert client.get("/api/renders", headers=H).json()["renders"][0]["by"] == "claude"


def test_projects(tools: Tools) -> None:
    assert tools("create_project", name="reel", aspect="9:16") == {"project": "reel", "version": 0}
    assert tools("list_projects")["current"] == "reel"
    assert tools("get_timeline")["format"]["height"] == 3840
    assert tools("open_project", name="trip")["media"] == 3


def test_server_not_running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CUTROOM_RUNTIME_DIR", str(tmp_path / "nothing"))
    conn = Connection()
    with pytest.raises(CutroomError, match="isn't running"):
        conn.get("/timeline")
    message = Tools.__new__(Tools)
    message.server = build_server(conn)
    assert message.error("get_timeline").endswith(NOT_RUNNING)


def test_runtime_file_points_at_a_closed_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "token").write_text("x")
    (tmp_path / "server.json").write_text(json.dumps({"host": "127.0.0.1", "port": 1}))
    monkeypatch.setenv("CUTROOM_RUNTIME_DIR", str(tmp_path))
    with pytest.raises(CutroomError, match="isn't running"):
        Connection().get("/timeline")


# Pure helpers


def test_snap_crop() -> None:
    uhd, vertical = (3840, 2160), (2160, 3840)
    assert snap_crop(uhd, uhd) == ({"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}, None)
    crop, note = snap_crop(uhd, (2160, 2160), w=0.5)
    assert crop["h"] == round(0.5 * 3840 / 2160, 4) and note is None
    crop, note = snap_crop(uhd, uhd, w=0.5, h=0.9)
    assert note and "doesn't match" in note
    crop, note = snap_crop(uhd, vertical, h=1.0)
    assert crop["w"] == 0.3164
    crop, note = snap_crop(vertical, uhd, w=1.0)
    assert crop["h"] == 0.3164 and note is None
    crop, note = snap_crop(vertical, uhd, h=0.9)
    assert crop == {"x": 0.0, "y": 0.3418, "w": 1.0, "h": 0.3164} and "reduced" in note  # type: ignore[operator]


def test_resolve_selection_drops_what_is_gone() -> None:
    t = Timeline(project="p", sequence=[Clip(id="c1", source="v1", out=4), Clip(id="c2", source="v1", in_=1, out=3)])
    out = resolve(Selection(clips=["c2", "c7"]), t, {"v1": "Beach"})
    assert [c["id"] for c in out["selection"]["clips"]] == ["c2"]
    assert out["selection"]["clips"][0]["start"] == 4
    assert resolve(Selection(clips=["c7"]), t, {})["selection"] is None
    assert resolve(Selection(range=TimeRange(start=0, end=1)), t, {})["selection"]["range"]["clips"] == ["c1"]


def test_still_helpers() -> None:
    clip = Clip(id="c1", source="v1", in_=2, out=6)
    assert source_time(clip, None) == 4
    assert source_time(clip, 1) == 3
    assert source_time(clip, 99) == pytest.approx(5.96)
    tight = report((3840, 2160), Crop(x=0.25, y=0.25, w=0.5, h=0.5), Format())
    assert tight["cropPixels"] == [1920, 1080] and tight["scale"] == 2 and "soft" in tight["warning"]
    assert "warning" not in report((7680, 4320), Crop(w=0.5, h=0.5), Format())
    assert is_still_name("still-c1-4000.jpg") and is_still_name("still-c1-4000-view.jpg")
    assert not is_still_name("../still-c1-4000.jpg") and not is_still_name("still-c1.jpg")


# A real frame through FFmpeg


@pytest.mark.skipif(TOOLS_FOUND is None, reason="FFmpeg not installed")
def test_check_frame_pulls_a_full_resolution_still(tools: Tools, client: TestClient, tmp_path: Path) -> None:
    assert TOOLS_FOUND is not None
    src = tmp_path / "footage" / "Pattern.mp4"
    subprocess.run(
        [TOOLS_FOUND.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
         "-i", "testsrc2=size=1280x720:rate=25:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src)],
        check=True, timeout=60,
    )  # fmt: skip
    media_id = _add_media(client, src, ffmpeg.probe(TOOLS_FOUND, src))
    tools("add_clip", source=media_id, in_point=0.5, out_point=2.5)
    tools("set_format", aspect="16:9", width=1280, height=720)
    tools("set_crop", clip="c1", w=0.5)

    result = tools.raw("check_frame", clip="c1", at=1)
    assert not result.is_error, result.content[0].text
    data = json.loads(result.content[0].text)
    assert data["sourceTime"] == 1.5
    assert data["cropPixels"] == [640, 360] and data["scale"] == 2.0 and "warning" in data
    assert Path(data["path"]).is_file()
    image = result.content[1]
    assert image.type == "image" and image.mime_type == "image/jpeg"
    assert data["url"].endswith(".jpg")
    # The full still is served to the dashboard with the media cookie.
    client.post("/api/session", headers=H)
    assert client.get(data["url"]).status_code == 200
