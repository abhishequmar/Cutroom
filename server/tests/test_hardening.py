"""M13: plain error messages, you/Claude conflicts, project switches, dead-connection pings."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cutroom import app as app_module
from cutroom import errors
from cutroom.app import create_app
from cutroom.media.probe import MediaInfo

TOKEN = "test-token-123"
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
WS_URL = f"ws://127.0.0.1:{PORT}/api/ws"
H = {"X-Cutroom-Token": TOKEN}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(TOKEN, PORT, projects_dir=tmp_path / "projects"), base_url=BASE) as c:
        assert c.post("/api/projects", json={"name": "trip"}, headers=H).status_code == 201
        original = tmp_path / "A.mp4"
        original.write_bytes(b"stand-in")
        library = c.app.state.editor.library  # type: ignore[attr-defined]
        (item,), _ = library.add([original])
        library.update(item.id, info=MediaInfo(kind="video", duration=10, width=3840, height=2160), status="ready")
        yield c


def send(c: TestClient, by: str, *commands: dict, **extra: object):
    return c.post("/api/commands", json={"by": by, "commands": list(commands), **extra}, headers=H)


# Error messages


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"by": "you", "commands": [{"type": "add_clip", "source": "v1", "in": -1}]}, "Command 1 (add_clip): in must be 0 or more."),
        ({"by": "you", "commands": [{"type": "add_clip", "source": "v1", "out": "abc"}]}, "Command 1 (add_clip): out must be a number."),
        ({"by": "you", "commands": [{"type": "set_crop", "clip": "c1", "x": 0.5}]}, "Command 1 (set_crop): y is missing; Command 1 (set_crop): w is missing"),
        ({"by": "you", "commands": [{"type": "bogus"}]}, "Command 1: there is no command called 'bogus'"),
        ({"by": "you", "commands": []}, "Commands can't be empty."),
        ({"by": "robot", "commands": [{"type": "remove_clip", "clip": "c1"}]}, "By must be 'you', 'claude' or 'app'."),
        ({"by": "you", "commands": [{"type": "move_clip", "clip": "c1"}]}, "Command 1 (move_clip): give exactly one of after or before."),
        ({"by": "you", "commands": [{"type": "set_mix", "track": "m1", "volume": 2}]}, "Command 1 (set_mix): volume must be 1 or less."),
    ],
)
def test_refusals_read_as_plain_sentences(client: TestClient, body: dict, expected: str) -> None:
    res = client.post("/api/commands", json=body, headers=H)
    assert res.status_code == 422
    assert res.json()["error"].startswith(expected), res.json()["error"]


def test_plain_falls_back_to_pydantic_text() -> None:
    assert errors.plain([{"loc": ("body", "x"), "type": "weird", "msg": "Value error, odd"}]) == "X: odd."


def test_an_unexpected_failure_still_answers_with_a_sentence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app(TOKEN, PORT, projects_dir=tmp_path)

    def boom() -> dict:
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(app.state.editor, "state", boom)
    with TestClient(app, base_url=BASE, raise_server_exceptions=False) as c:
        res = c.get("/api/state", headers=H)
    assert res.status_code == 500
    assert res.json() == {"error": "Something went wrong inside Cutroom (RuntimeError: disk on fire). Nothing was changed."}


# You and Claude


def test_claude_leaves_the_format_you_chose(client: TestClient) -> None:
    nine_sixteen = {"type": "set_format", "aspect": "9:16", "width": 2160, "height": 3840}
    sixteen_nine = {"type": "set_format", "aspect": "16:9", "width": 3840, "height": 2160}
    assert send(client, "claude", nine_sixteen).status_code == 200  # Claude's own format: Claude may change it
    assert send(client, "you", sixteen_nine).status_code == 200
    res = send(client, "claude", nine_sixteen)
    assert res.status_code == 422 and "You set the format by hand" in res.json()["error"]
    assert send(client, "claude", {**nine_sixteen, "override": True}).status_code == 200
    assert client.get("/api/timeline", headers=H).json()["format"]["setBy"] == "claude"


def test_an_edit_for_another_project_is_refused(client: TestClient) -> None:
    add = {"type": "add_clip", "source": "v1", "out": 4}
    assert send(client, "claude", add, project="trip").status_code == 200
    client.post("/api/projects", json={"name": "reel"}, headers=H)  # the user switches projects
    res = send(client, "claude", add, project="trip")
    assert res.status_code == 409
    assert "now 'reel', not 'trip'" in res.json()["error"] and "Nothing was changed" in res.json()["error"]
    assert client.post("/api/undo", json={"by": "claude", "project": "trip"}, headers=H).status_code == 409
    assert client.get("/api/timeline", headers=H).json()["sequence"] == []
    # Without a project the edit goes to whatever is open (the dashboard always edits what it shows).
    assert send(client, "you", {"type": "add_soundtrack"}).status_code == 200


# Dead connections


def test_a_quiet_socket_gets_pings(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_module, "PING_EVERY", 0.05)
    with client.websocket_connect(WS_URL, subprotocols=["cutroom", TOKEN]) as ws:
        assert ws.receive_json()["type"] == "hello"
        assert ws.receive_json()["type"] == "state"
        assert ws.receive_json() == {"type": "ping"}
