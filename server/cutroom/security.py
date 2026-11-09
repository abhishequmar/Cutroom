"""Protects the local server from other websites and other machines.

Any web page the user visits can send requests to ``localhost``. This server
can read files and start FFmpeg, so every API request and WebSocket must pass:

1. **Host check**: the Host header must name this server. Blocks DNS-rebinding
   attacks, where an attacker's domain is pointed at 127.0.0.1.
2. **Origin check**: if the browser sends an Origin, it must be the dashboard
   (or the Vite dev server). Blocks cross-site requests.
3. **Session token**: a random token generated at each start. HTTP sends it in
   ``X-Cutroom-Token``; the WebSocket sends it as the second subprotocol, since
   browsers cannot set headers on WebSockets.

Static dashboard files only need the Host check: they contain no user data.

Prepared media under ``/media`` (proxies, thumbnails, waveforms) is loaded by
``<video>`` and ``<img>``, which can't send headers. The dashboard trades its
token for an HttpOnly, SameSite=Strict cookie at ``POST /api/session``; media
requests need the Host check, the Origin check and that cookie. Other websites
can't read the cookie, and SameSite=Strict keeps browsers from sending it with
their requests.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from pathlib import Path
from typing import Iterable

from starlette.types import ASGIApp, Receive, Scope, Send

from .config import DEV_PORT

TOKEN_HEADER = "x-cutroom-token"
WS_SUBPROTOCOL = "cutroom"
API_PREFIX = "/api"
MEDIA_PREFIX = "/media"
MEDIA_COOKIE = "cutroom_media"


def make_token() -> str:
    return secrets.token_urlsafe(32)


def media_key(token: str) -> str:
    """The media cookie's value: derived from the session token, so it changes with each start."""
    return hmac.new(token.encode(), b"cutroom media cookie", hashlib.sha256).hexdigest()


def media_cookie_header(token: str) -> str:
    return f"{MEDIA_COOKIE}={media_key(token)}; Path={MEDIA_PREFIX}; HttpOnly; SameSite=Strict"


def _cookie(scope: Scope, name: str) -> str | None:
    raw = _header(scope, "cookie")
    if not raw:
        return None
    for part in raw.split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    return None


def write_runtime(runtime_dir: Path, token: str, port: int) -> Path:
    """Save the token and port so local tools (the MCP server) can connect."""
    runtime_dir.mkdir(parents=True, exist_ok=True)
    token_file = runtime_dir / "token"
    token_file.write_text(token, encoding="utf-8")
    (runtime_dir / "server.json").write_text(
        json.dumps({"host": "127.0.0.1", "port": port}), encoding="utf-8"
    )
    try:
        token_file.chmod(0o600)
    except OSError:
        pass  # Windows ignores POSIX modes; the file lives in the user's profile.
    return token_file


def allowed_hosts(port: int) -> set[str]:
    return {f"127.0.0.1:{port}", f"localhost:{port}"}


def allowed_origins(port: int) -> set[str]:
    origins: set[str] = set()
    for p in (port, DEV_PORT):
        origins |= {f"http://127.0.0.1:{p}", f"http://localhost:{p}"}
    return origins


def _header(scope: Scope, name: str) -> str | None:
    target = name.lower().encode("latin-1")
    for key, value in scope.get("headers", []):
        if key.lower() == target:
            return value.decode("latin-1")
    return None


def ws_token(subprotocol_header: str | None) -> str | None:
    """Return the token from ``Sec-WebSocket-Protocol: cutroom, <token>``."""
    if not subprotocol_header:
        return None
    parts = [p.strip() for p in subprotocol_header.split(",")]
    if len(parts) == 2 and parts[0] == WS_SUBPROTOCOL and parts[1]:
        return parts[1]
    return None


class SecurityMiddleware:
    """Pure ASGI middleware so it covers both HTTP and WebSocket traffic."""

    def __init__(
        self,
        app: ASGIApp,
        token: str,
        port: int,
        extra_origins: Iterable[str] = (),
    ) -> None:
        self.app = app
        self.token = token
        self.media_key = media_key(token)
        self.hosts = allowed_hosts(port)
        self.origins = allowed_origins(port) | set(extra_origins)

    def _token_ok(self, presented: str | None) -> bool:
        return presented is not None and secrets.compare_digest(presented, self.token)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        host = _header(scope, "host")
        if host not in self.hosts:
            await self._reject(kind, send, 403, "Unknown host. Open Cutroom at http://127.0.0.1.")
            return

        path: str = scope.get("path", "")
        is_api = path == API_PREFIX or path.startswith(API_PREFIX + "/")
        is_media = path.startswith(MEDIA_PREFIX + "/")
        if not (is_api or is_media):
            await self.app(scope, receive, send)
            return

        origin = _header(scope, "origin")
        if origin is not None and origin not in self.origins:
            await self._reject(kind, send, 403, "Requests from other websites are not allowed.")
            return

        if is_media:
            cookie = _cookie(scope, MEDIA_COOKIE)
            if kind != "http" or cookie is None or not secrets.compare_digest(cookie, self.media_key):
                await self._reject(kind, send, 401, "Open Cutroom from start.bat to load media.")
                return
            await self.app(scope, receive, send)
            return

        if kind == "http":
            presented = _header(scope, TOKEN_HEADER)
        else:
            presented = ws_token(_header(scope, "sec-websocket-protocol"))
        if not self._token_ok(presented):
            await self._reject(
                kind, send, 401, "Missing or wrong session token. Open Cutroom from start.bat."
            )
            return

        await self.app(scope, receive, send)

    @staticmethod
    async def _reject(kind: str, send: Send, status: int, message: str) -> None:
        if kind == "websocket":
            # Closing before accept makes the server answer the handshake with 403.
            await send({"type": "websocket.close", "code": 1008})
            return
        body = json.dumps({"error": message}).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("latin-1")),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
