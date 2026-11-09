"""The MCP server's only link to Cutroom: HTTP calls to the local FastAPI server.

The server writes its port to ``.runtime/server.json`` and a fresh session token to
``.runtime/token`` each time it starts. Both are read again whenever a call fails to
connect or is refused, so restarting Cutroom doesn't need Claude Code restarted.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

import httpx

from cutroom.config import RUNTIME_DIR

TOKEN_HEADER = "X-Cutroom-Token"
TIMEOUT = httpx.Timeout(10.0, read=240.0)

NOT_RUNNING = "Cutroom isn't running. Ask the user to start it with start.bat, then try again."


class CutroomError(Exception):
    """A plain sentence for Claude: a refused command, a missing project, a server that's down."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def runtime_dir() -> Path:
    raw = os.environ.get("CUTROOM_RUNTIME_DIR")
    return Path(raw) if raw else RUNTIME_DIR


def read_runtime(folder: Path) -> tuple[str, str]:
    """Base URL and token of the running server."""
    try:
        token = (folder / "token").read_text(encoding="utf-8").strip()
        info = json.loads((folder / "server.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CutroomError(NOT_RUNNING) from exc
    host = info.get("host", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost"):
        raise CutroomError(f"Cutroom's runtime file names {host!r}; it only ever runs on 127.0.0.1")
    return f"http://{host}:{int(info['port'])}", token


class Connection:
    """Talks to the Cutroom server. ``client`` and ``token`` are given in tests."""

    def __init__(self, client: httpx.Client | None = None, token: str | None = None) -> None:
        self._client = client
        self._own_client = client is None
        self._token = token
        self._fixed = client is not None
        self._media_cookie = False
        self._lock = threading.Lock()

    def _connect(self, fresh: bool = False) -> tuple[httpx.Client, str]:
        with self._lock:
            if self._fixed:
                assert self._client is not None and self._token is not None
                return self._client, self._token
            if fresh or self._client is None or self._token is None:
                base, token = read_runtime(runtime_dir())
                if self._client is None or str(self._client.base_url).rstrip("/") != base:
                    if self._client is not None:
                        self._client.close()
                    # No proxies from the environment: this is a loopback call.
                    self._client = httpx.Client(base_url=base, timeout=TIMEOUT, trust_env=False)
                    self._media_cookie = False
                if token != self._token:
                    self._media_cookie = False
                self._token = token
            return self._client, self._token

    def request(self, method: str, path: str, body: Any = None, params: dict | None = None) -> Any:
        """Call ``/api<path>`` and return its JSON, or raise ``CutroomError`` with the server's sentence."""
        for attempt in (0, 1):
            client, token = self._connect(fresh=attempt == 1)
            try:
                res = client.request(
                    method, f"/api{path}", json=body, params=params, headers={TOKEN_HEADER: token}
                )
            except httpx.TransportError as exc:
                if attempt == 0 and not self._fixed:
                    continue  # The server may have restarted on another port.
                raise CutroomError(NOT_RUNNING) from exc
            if res.status_code == 401 and attempt == 0 and not self._fixed:
                continue  # New token after a restart.
            return _json(res)
        raise CutroomError(NOT_RUNNING)  # pragma: no cover

    def get(self, path: str, **params: Any) -> Any:
        return self.request("GET", path, params={k: v for k, v in params.items() if v is not None} or None)

    def post(self, path: str, body: Any) -> Any:
        return self.request("POST", path, body)

    def media_bytes(self, url: str) -> bytes:
        """A prepared file (contact sheet, still) from its ``/media/...`` URL."""
        if not url.startswith("/media/"):
            raise CutroomError(f"Not a Cutroom media URL: {url}")
        for attempt in (0, 1):
            if not self._media_cookie or attempt == 1:
                self.post("/session", {})  # Sets the media cookie on this client.
                self._media_cookie = True
            client, _ = self._connect()
            try:
                res = client.get(url)
            except httpx.TransportError as exc:
                raise CutroomError(NOT_RUNNING) from exc
            if res.status_code == 401 and attempt == 0:
                continue
            if res.status_code != 200:
                _json(res)
            return res.content
        raise CutroomError("Cutroom refused to send that file")  # pragma: no cover

    def close(self) -> None:
        if self._own_client and self._client is not None:
            self._client.close()


def _json(res: httpx.Response) -> Any:
    try:
        data = res.json()
    except ValueError:
        data = None
    if res.status_code >= 400:
        message = data.get("error") if isinstance(data, dict) else None
        raise CutroomError(message or f"Cutroom answered {res.status_code}", res.status_code)
    return data
