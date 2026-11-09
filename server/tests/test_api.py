"""Commands over HTTP, and live updates to every connected client."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cutroom.app import create_app
from cutroom.media.probe import MediaInfo

TOKEN = "test-token-123"
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
WS_URL = f"ws://127.0.0.1:{PORT}/api/ws"
H = {"X-Cutroom-Token": TOKEN}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    # One TestClient context = one event loop for HTTP and WebSockets, like uvicorn.
    with TestClient(create_app(TOKEN, PORT, projects_dir=tmp_path), base_url=BASE) as c:
        yield c


@pytest.fixture
def project(client: TestClient, tmp_path: Path) -> TestClient:
    res = client.post("/api/projects", json={"name": "trip"}, headers=H)
    assert res.status_code == 201
    # Put a 10-second video "A.mp4" in the bin as v1, without needing FFmpeg.
    original = tmp_path / "footage" / "A.mp4"
    original.parent.mkdir()
    original.write_bytes(b"not really a video")
    library = client.app.state.editor.library  # type: ignore[attr-defined]
    (item,), _ = library.add([original])
    library.update(item.id, info=MediaInfo(kind="video", duration=10, width=3840, height=2160), status="ready")
    return client


def send(client: TestClient, by: str, *commands: dict, label: str | None = None):
    body: dict = {"by": by, "commands": list(commands)}
    if label:
        body["label"] = label
    return client.post("/api/commands", json=body, headers=H)


ADD = {"type": "add_clip", "source": "v1", "out": 5}


def connect(client: TestClient):
    ws = client.websocket_connect(WS_URL, subprotocols=["cutroom", TOKEN])
    return ws


def test_commands_need_the_token(project: TestClient) -> None:
    res = project.post("/api/commands", json={"by": "you", "commands": [ADD]})
    assert res.status_code == 401


def test_no_project_open(client: TestClient) -> None:
    res = send(client, "you", ADD)
    assert res.status_code == 409
    assert "No project is open" in res.json()["error"]
    assert client.get("/api/state", headers=H).json()["project"] is None


def test_create_list_and_open_projects(client: TestClient) -> None:
    client.post("/api/projects", json={"name": "trip"}, headers=H)
    client.post("/api/projects", json={"name": "harbour", "format": {"aspect": "9:16", "width": 1080, "height": 1920}}, headers=H)
    listing = client.get("/api/projects", headers=H).json()
    assert sorted(listing["projects"]) == ["harbour", "trip"]
    assert listing["current"] == "harbour"
    res = client.post("/api/projects/open", json={"name": "trip"}, headers=H)
    assert res.json()["project"] == "trip"
    assert client.post("/api/projects/open", json={"name": "nope"}, headers=H).status_code == 404
    assert client.post("/api/projects", json={"name": "trip"}, headers=H).status_code == 422


def test_command_applies_and_saves_a_version(project: TestClient, tmp_path: Path) -> None:
    res = send(project, "claude", ADD)
    assert res.status_code == 200
    body = res.json()
    assert body["entry"]["version"] == 1
    assert body["entry"]["who"] == "claude"
    assert body["entry"]["label"] == "Added A (c1) at the end"
    assert body["timeline"]["sequence"][0]["id"] == "c1"
    assert body["undo"]["version"] == 1
    assert (tmp_path / "trip" / "versions" / "000001.json").is_file()
    assert project.get("/api/timeline", headers=H).json()["version"] == 1


def test_bad_command_is_refused_with_a_readable_error(project: TestClient) -> None:
    res = send(project, "claude", {"type": "move_clip", "clip": "c9", "after": "c1"})
    assert res.status_code == 422
    assert res.json()["error"] == "There is no clip 'c9' on the timeline"
    res = send(project, "claude", {"type": "teleport"})
    assert res.status_code == 422
    assert "error" in res.json()
    assert project.get("/api/timeline", headers=H).json()["version"] == 0


def test_a_group_is_one_version_and_one_undo(project: TestClient) -> None:
    res = send(project, "claude", ADD, ADD, {"type": "move_clip", "clip": "c2", "before": "c1"}, label="Built a first cut")
    entry = res.json()["entry"]
    assert entry["version"] == 1
    assert entry["label"] == "Built a first cut"
    assert len(entry["details"]) == 3
    project.post("/api/undo", json={"by": "you"}, headers=H)
    assert project.get("/api/timeline", headers=H).json()["sequence"] == []


def test_a_failing_group_changes_nothing(project: TestClient) -> None:
    res = send(project, "claude", ADD, {"type": "remove_clip", "clip": "c7"})
    assert res.status_code == 422
    assert res.json()["error"].startswith("Step 2")
    assert project.get("/api/timeline", headers=H).json()["sequence"] == []


def test_activity_since(project: TestClient) -> None:
    send(project, "claude", ADD)
    send(project, "you", {"type": "trim_clip", "clip": "c1", "out": 4})
    activity = project.get("/api/activity?since=1", headers=H).json()["activity"]
    assert [(a["version"], a["who"]) for a in activity] == [(2, "you")]


def test_old_versions_are_readable(project: TestClient) -> None:
    send(project, "claude", ADD)
    assert project.get("/api/timeline/versions/0", headers=H).json()["sequence"] == []
    assert project.get("/api/timeline/versions/9", headers=H).status_code == 422


def test_undo_and_redo(project: TestClient) -> None:
    send(project, "claude", ADD)
    res = project.post("/api/undo", json={"by": "you"}, headers=H).json()
    assert res["entry"]["label"] == "Undid: Added A (c1) at the end"
    assert res["redo"]["version"] == 1
    res = project.post("/api/redo", json={"by": "you"}, headers=H).json()
    assert len(res["timeline"]["sequence"]) == 1
    assert project.post("/api/redo", json={"by": "you"}, headers=H).json()["error"] == "Nothing to redo"


def test_claude_does_not_undo_your_edit_unless_asked(project: TestClient) -> None:
    send(project, "you", ADD)
    res = project.post("/api/undo", json={"by": "claude"}, headers=H)
    assert res.status_code == 422
    assert "your own edit" in res.json()["error"]
    res = project.post("/api/undo", json={"by": "claude", "override": True}, headers=H)
    assert res.status_code == 200


def test_claude_leaves_your_clip_alone(project: TestClient) -> None:
    send(project, "you", ADD)
    res = send(project, "claude", {"type": "trim_clip", "clip": "c1", "out": 2})
    assert res.status_code == 422
    assert "by hand" in res.json()["error"]


# Live updates


def test_websocket_starts_with_the_current_state(project: TestClient) -> None:
    send(project, "claude", ADD)
    with connect(project) as ws:
        assert ws.receive_json()["type"] == "hello"
        state = ws.receive_json()
        assert state["type"] == "state"
        assert state["project"] == "trip"
        assert state["timeline"]["version"] == 1
        assert [a["version"] for a in state["activity"]] == [0, 1]
        assert state["undo"]["version"] == 1


def test_a_command_reaches_every_connected_client(project: TestClient) -> None:
    with connect(project) as dash, connect(project) as other:
        for ws in (dash, other):
            ws.receive_json()  # hello
            ws.receive_json()  # state

        send(project, "claude", ADD)

        for ws in (dash, other):
            msg = ws.receive_json()
            assert msg["type"] == "change"
            assert msg["entry"]["who"] == "claude"
            assert msg["entry"]["version"] == 1
            assert msg["timeline"]["sequence"][0]["source"] == "v1"


def test_changes_arrive_in_version_order(project: TestClient) -> None:
    with connect(project) as ws:
        ws.receive_json()
        ws.receive_json()
        send(project, "claude", ADD)
        send(project, "you", {"type": "trim_clip", "clip": "c1", "out": 3})
        project.post("/api/undo", json={"by": "you"}, headers=H)
        kinds = [(m["entry"]["version"], m["entry"]["kind"]) for m in (ws.receive_json() for _ in range(3))]
        assert kinds == [(1, "edit"), (2, "edit"), (3, "undo")]


def test_refused_commands_are_not_broadcast(project: TestClient) -> None:
    with connect(project) as ws:
        ws.receive_json()
        ws.receive_json()
        send(project, "claude", {"type": "remove_clip", "clip": "c9"})
        send(project, "claude", ADD)
        assert ws.receive_json()["entry"]["version"] == 1


def test_switching_project_sends_fresh_state(project: TestClient) -> None:
    with connect(project) as ws:
        ws.receive_json()
        ws.receive_json()
        project.post("/api/projects", json={"name": "harbour"}, headers=H)
        msg = ws.receive_json()
        assert (msg["type"], msg["project"]) == ("state", "harbour")


# Sources come from the media bin


def test_unknown_source_is_refused(project: TestClient) -> None:
    res = send(project, "claude", {"type": "add_clip", "source": "v9"})
    assert res.json()["error"] == "There is no video 'v9' in the media bin"


def test_add_clip_defaults_to_the_whole_source(project: TestClient) -> None:
    clip = send(project, "claude", {"type": "add_clip", "source": "v1"}).json()["timeline"]["sequence"][0]
    assert (clip["in"], clip["out"]) == (0, 10)


def test_out_past_the_end_of_the_source_is_refused(project: TestClient) -> None:
    send(project, "claude", ADD)
    res = send(project, "claude", {"type": "trim_clip", "clip": "c1", "out": 12})
    assert res.json()["error"] == "A (c1) is only 10s long, so it can't end at 12s"
