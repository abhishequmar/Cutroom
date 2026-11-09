"""FastAPI application: API routes, WebSocket, and the dashboard's static files."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from . import __version__
from .commands import AnyCommand
from .config import PROJECTS_DIR
from .editor import Editor, NoProject
from .models import Format, Model, Who
from .security import WS_SUBPROTOCOL, SecurityMiddleware
from .store import HistoryEntry, ProjectNotFound, StoreError

FALLBACK_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Cutroom</title>
<style>body{font:16px/1.6 system-ui,sans-serif;background:#111318;color:#e7e9ee;
display:grid;place-items:center;min-height:100vh;margin:0}main{max-width:36rem;padding:24px}
code{background:#21252d;padding:2px 6px;border-radius:4px}</style></head>
<body><main><h1>Cutroom is running</h1>
<p>The dashboard hasn't been built yet. Run <code>start.bat</code>, or build it with
<code>cd web &amp;&amp; npm install &amp;&amp; npm run build</code>, then reload this page.</p>
</main></body></html>"""

MAX_COMMANDS = 500


# Request bodies


class CommandRequest(Model):
    """One or more commands applied together as a single version and a single undo step."""

    by: Who
    commands: list[AnyCommand] = Field(min_length=1, max_length=MAX_COMMANDS)
    # Activity line for a group of commands, e.g. "Built a first cut".
    label: str | None = Field(None, min_length=1, max_length=200)


class UndoRequest(Model):
    by: Who
    override: bool = False


class NewProject(Model):
    name: str
    format: Format | None = None
    by: Who = "you"


class OpenProject(Model):
    name: str


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _readable(exc: RequestValidationError) -> str:
    parts = []
    for err in exc.errors():
        # Drop "body" and the union member names Pydantic adds for tagged unions.
        loc = [str(p) for p in err["loc"] if p != "body"]
        msg = str(err["msg"]).removeprefix("Value error, ")
        parts.append(f"{'.'.join(loc)}: {msg}" if loc else msg)
    return "; ".join(parts)


def create_app(
    token: str, port: int, web_dist: Path | None = None, projects_dir: Path | None = None
) -> FastAPI:
    app = FastAPI(title="Cutroom", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    editor = Editor(projects_dir or PROJECTS_DIR)
    app.state.editor = editor

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        return _error(422, _readable(exc))

    @app.exception_handler(NoProject)
    async def no_project(_: Request, exc: NoProject) -> JSONResponse:
        return _error(409, str(exc))

    @app.exception_handler(ProjectNotFound)
    async def not_found(_: Request, exc: ProjectNotFound) -> JSONResponse:
        return _error(404, str(exc))

    @app.exception_handler(StoreError)
    async def refused(_: Request, exc: StoreError) -> JSONResponse:
        return _error(422, str(exc))

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "running", "app": "cutroom", "version": __version__}

    # Projects

    @app.get("/api/projects")
    def projects() -> dict:
        current = editor.store.name if editor.store else None
        return {"projects": editor.projects(), "current": current}

    @app.post("/api/projects", status_code=201)
    async def create_project(body: NewProject) -> dict:
        await editor.create_project(body.name, body.format, body.by)
        return editor.state()

    @app.post("/api/projects/open")
    async def open_project(body: OpenProject) -> dict:
        await editor.open_project(body.name)
        return editor.state()

    @app.get("/api/state")
    def state() -> dict:
        return editor.state()

    # Timeline

    @app.get("/api/timeline")
    def timeline() -> dict:
        return editor.timeline().to_json_data()

    @app.get("/api/timeline/versions/{version}")
    def timeline_version(version: int) -> dict:
        return editor.require_store().get_version(version).to_json_data()

    @app.get("/api/activity")
    def activity(since: Annotated[int | None, Query(ge=0)] = None) -> dict:
        return {"activity": editor.activity(since)}

    @app.post("/api/commands")
    async def run_commands(body: CommandRequest) -> dict:
        entry = await editor.run(body.commands, body.by, body.label)
        return _result(entry)

    @app.post("/api/undo")
    async def undo(body: UndoRequest) -> dict:
        return _result(await editor.undo(body.by, body.override))

    @app.post("/api/redo")
    async def redo(body: UndoRequest) -> dict:
        return _result(await editor.redo(body.by, body.override))

    def _result(entry: HistoryEntry) -> dict:
        """The change that was made, in the same shape the WebSocket broadcasts."""
        msg = editor.change_message(editor.require_store(), entry)
        return {k: v for k, v in msg.items() if k != "type"}

    # Live updates

    @app.websocket("/api/ws")
    async def events(ws: WebSocket) -> None:
        await ws.accept(subprotocol=WS_SUBPROTOCOL)
        await ws.send_json({"type": "hello", "version": __version__})
        client = await editor.connect()

        async def pump() -> None:
            while True:
                await ws.send_json(await client.queue.get())

        sender = asyncio.create_task(pump())
        try:
            # Clients don't send commands here (those go over HTTP); this just
            # notices when the connection closes.
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            editor.disconnect(client)
            sender.cancel()

    if web_dist is not None and (web_dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="dashboard")
    else:

        @app.get("/", response_class=HTMLResponse)
        def fallback() -> str:
            return FALLBACK_PAGE

    app.add_middleware(SecurityMiddleware, token=token, port=port)
    return app
