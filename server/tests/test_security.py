from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from cutroom.app import create_app
from cutroom.security import ws_token, write_runtime

TOKEN = "test-token-123"
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
WS_URL = f"ws://127.0.0.1:{PORT}/api/ws"


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app(token=TOKEN, port=PORT), base_url=BASE)


def auth(**extra: str) -> dict[str, str]:
    return {"X-Cutroom-Token": TOKEN, **extra}


def test_health_with_token(client: TestClient) -> None:
    res = client.get("/api/health", headers=auth())
    assert res.status_code == 200
    assert res.json()["status"] == "running"


def test_health_without_token_is_refused(client: TestClient) -> None:
    res = client.get("/api/health")
    assert res.status_code == 401
    assert "token" in res.json()["error"]


def test_wrong_token_is_refused(client: TestClient) -> None:
    res = client.get("/api/health", headers={"X-Cutroom-Token": "nope"})
    assert res.status_code == 401


def test_other_website_origin_is_refused(client: TestClient) -> None:
    res = client.get("/api/health", headers=auth(Origin="https://evil.example"))
    assert res.status_code == 403


@pytest.mark.parametrize("origin", [BASE, f"http://localhost:{PORT}", "http://localhost:5173"])
def test_dashboard_origins_are_allowed(client: TestClient, origin: str) -> None:
    res = client.get("/api/health", headers=auth(Origin=origin))
    assert res.status_code == 200


def test_unknown_host_is_refused_even_with_token(client: TestClient) -> None:
    # A DNS-rebinding attack arrives with the attacker's hostname.
    res = client.get("/api/health", headers=auth(Host="evil.example:8765"))
    assert res.status_code == 403


def test_dashboard_page_needs_no_token(client: TestClient) -> None:
    res = client.get("/")
    assert res.status_code == 200
    assert "Cutroom is running" in res.text


def test_static_dashboard_is_served_when_built(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<p>dashboard</p>", encoding="utf-8")
    c = TestClient(create_app(token=TOKEN, port=PORT, web_dist=tmp_path), base_url=BASE)
    assert c.get("/").text == "<p>dashboard</p>"
    assert c.get("/api/health").status_code == 401


def test_websocket_with_token(client: TestClient) -> None:
    with client.websocket_connect(WS_URL, subprotocols=["cutroom", TOKEN]) as ws:
        assert ws.receive_json()["type"] == "hello"


@pytest.mark.parametrize("protocols", [None, ["cutroom"], ["cutroom", "wrong"], ["other", TOKEN]])
def test_websocket_without_valid_token_is_refused(client: TestClient, protocols: list[str] | None) -> None:
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(WS_URL, subprotocols=protocols) as ws:
            ws.receive_json()


def test_websocket_from_other_origin_is_refused(client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            WS_URL, subprotocols=["cutroom", TOKEN], headers={"Origin": "https://evil.example"}
        ) as ws:
            ws.receive_json()


def test_ws_token_parsing() -> None:
    assert ws_token("cutroom, abc") == "abc"
    assert ws_token("cutroom,abc") == "abc"
    assert ws_token("cutroom") is None
    assert ws_token(None) is None
    assert ws_token("other, abc") is None


def test_runtime_files_written(tmp_path: Path) -> None:
    write_runtime(tmp_path / ".runtime", "tok", 9000)
    assert (tmp_path / ".runtime" / "token").read_text(encoding="utf-8") == "tok"
    assert '"port": 9000' in (tmp_path / ".runtime" / "server.json").read_text(encoding="utf-8")
