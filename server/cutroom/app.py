"""FastAPI application: API routes, WebSocket, and the dashboard's static files."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .security import WS_SUBPROTOCOL, SecurityMiddleware

FALLBACK_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Cutroom</title>
<style>body{font:16px/1.6 system-ui,sans-serif;background:#111318;color:#e7e9ee;
display:grid;place-items:center;min-height:100vh;margin:0}main{max-width:36rem;padding:24px}
code{background:#21252d;padding:2px 6px;border-radius:4px}</style></head>
<body><main><h1>Cutroom is running</h1>
<p>The dashboard hasn't been built yet. Run <code>start.bat</code>, or build it with
<code>cd web &amp;&amp; npm install &amp;&amp; npm run build</code>, then reload this page.</p>
</main></body></html>"""


def create_app(token: str, port: int, web_dist: Path | None = None) -> FastAPI:
    app = FastAPI(title="Cutroom", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "running", "app": "cutroom", "version": __version__}

    @app.websocket("/api/ws")
    async def events(ws: WebSocket) -> None:
        # M3 turns this into the live-update channel. For now it confirms the
        # connection so the dashboard can show that live updates will work.
        await ws.accept(subprotocol=WS_SUBPROTOCOL)
        await ws.send_json({"type": "hello", "version": __version__})
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass

    if web_dist is not None and (web_dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="dashboard")
    else:

        @app.get("/", response_class=HTMLResponse)
        def fallback() -> str:
            return FALLBACK_PAGE

    app.add_middleware(SecurityMiddleware, token=token, port=port)
    return app
