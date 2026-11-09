"""FastAPI application: API routes, WebSocket, and the dashboard's static files."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from . import __version__, errors
from .commands import AnyCommand
from .config import PROJECTS_DIR
from .editor import Editor, MediaNotFound, NoProject, ProjectChanged
from .folders import FolderError, list_folder, roots
from .library import ANALYSIS_FILES, CACHE_DIR, SONG_FILES, VIDEO_FILES
from .media.export import Preset
from .media.ffmpeg import Tools
from .models import ID_PATTERN, Format, Model, Who
from .selection import Selection
from .security import WS_SUBPROTOCOL, SecurityMiddleware, media_cookie_header
from .stills import is_still_name
from .store import PROJECT_NAME, HistoryEntry, ProjectNotFound, StoreError

PREPARED_NAMES = (
    set(VIDEO_FILES.values()) | set(SONG_FILES.values()) | {n for names in ANALYSIS_FILES.values() for n in names.values()}
)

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
# Seconds between pings on a quiet WebSocket, so a dashboard notices a dead connection (a laptop that slept).
PING_EVERY = 15.0

log = logging.getLogger("cutroom.app")


# Request bodies


class CommandRequest(Model):
    """One or more commands applied together as a single version and a single undo step."""

    by: Who
    commands: list[AnyCommand] = Field(min_length=1, max_length=MAX_COMMANDS)
    # Activity line for a group of commands, e.g. "Built a first cut".
    label: str | None = Field(None, min_length=1, max_length=200)
    # The project the sender is editing; refused with 409 if another one is open now.
    project: str | None = None


class UndoRequest(Model):
    by: Who
    override: bool = False
    project: str | None = None


class NewProject(Model):
    name: str
    format: Format | None = None
    by: Who = "you"


class OpenProject(Model):
    name: str


class FrameRequest(Model):
    clip: str = Field(pattern=ID_PATTERN)
    # Seconds into the clip (0 is its first frame); the middle when left out.
    at: float | None = Field(None, ge=0)


class RenderRequest(Model):
    by: Who
    # "full" is the format's size (3840×2160 for 16:9); "half" is 1080p-class and faster.
    preset: Preset | None = None


class RenderAction(Model):
    by: Who = "you"


class ImportRequest(Model):
    """Files and/or folders to add to the bin."""

    paths: list[str] = Field(min_length=1, max_length=500)
    recursive: bool = False


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def _readable(exc: RequestValidationError) -> str:
    return errors.plain(exc.errors())


def create_app(
    token: str,
    port: int,
    web_dist: Path | None = None,
    projects_dir: Path | None = None,
    tools: Tools | None = None,
) -> FastAPI:
    """``tools`` is FFmpeg; without it the editor works but can't import media."""
    projects_dir = projects_dir or PROJECTS_DIR
    editor = Editor(projects_dir, tools)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        editor.start(asyncio.get_running_loop())
        try:
            yield
        finally:
            await asyncio.to_thread(editor.stop)

    app = FastAPI(
        title="Cutroom", version=__version__, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.state.editor = editor

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        return _error(422, _readable(exc))

    @app.exception_handler(Exception)
    async def crashed(_: Request, exc: Exception) -> JSONResponse:
        log.exception("Unexpected error")
        return _error(500, f"Something went wrong inside Cutroom ({type(exc).__name__}: {exc}). Nothing was changed.")

    @app.exception_handler(ProjectChanged)
    async def project_changed(_: Request, exc: ProjectChanged) -> JSONResponse:
        return _error(409, str(exc))

    @app.exception_handler(NoProject)
    async def no_project(_: Request, exc: NoProject) -> JSONResponse:
        return _error(409, str(exc))

    @app.exception_handler(MediaNotFound)
    async def no_media(_: Request, exc: MediaNotFound) -> JSONResponse:
        return _error(404, str(exc))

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

    @app.post("/api/session")
    def session(response: Response) -> dict:
        """Trade the token for the media cookie, so <video> and <img> can load prepared media."""
        response.headers["set-cookie"] = media_cookie_header(token)
        return {"media": True}

    # Import and the media bin

    @app.get("/api/folders")
    def folders(path: str | None = None) -> dict:
        if not path:
            return {"path": None, "parent": None, "roots": roots(), "folders": [], "files": []}
        try:
            return {**list_folder(path), "roots": roots()}
        except FolderError as exc:
            return _error(404, str(exc))  # type: ignore[return-value]

    @app.get("/api/media")
    def media() -> dict:
        editor.require_store()
        return {"media": editor.media(), "jobs": editor.jobs_summary()}

    @app.get("/api/media/{media_id}")
    def media_item(media_id: str) -> dict:
        library = editor.require_library()
        item = library.get(media_id)
        if item is None:
            return _error(404, f"There is no media {media_id!r} in the bin")  # type: ignore[return-value]
        return editor.media_item(library, item)

    @app.get("/api/analysis")
    def analysis_overview() -> dict:
        return {"media": editor.analysis_overview(), "jobs": editor.jobs_summary()}

    @app.get("/api/media/{media_id}/analysis")
    def media_analysis(media_id: str, words: bool = False, beats: bool = False) -> dict:
        """Compact analysis: transcript, silences, scenes and contact sheet, or tempo and bars."""
        return editor.analysis_of(media_id, words, beats)

    @app.post("/api/media/import")
    async def import_media(body: ImportRequest) -> dict:
        return await editor.import_media(body.paths, body.recursive)

    @app.post("/api/media/{media_id}/retry")
    async def retry_media(media_id: str) -> dict:
        return await editor.retry_media(media_id)

    @app.get("/media/{project}/{media_id}/{name}")
    def media_file(project: str, media_id: str, name: str) -> Response:
        if not (
            PROJECT_NAME.match(project)
            and re.match(ID_PATTERN, media_id)
            and (name in PREPARED_NAMES or is_still_name(name))
        ):
            return _error(404, "No such media file")
        path = projects_dir / project / CACHE_DIR / media_id / name
        if not path.is_file():
            return _error(404, "That file isn't prepared yet")
        return FileResponse(path, headers={"Cache-Control": "private, no-cache"})

    @app.post("/api/commands")
    async def run_commands(body: CommandRequest) -> dict:
        entry, created = await editor.run_detailed(body.commands, body.by, body.label, body.project)
        return {**_result(entry), "created": created}

    # Selection, frame checks and export

    @app.get("/api/selection")
    def get_selection() -> dict:
        return editor.selection()

    @app.put("/api/selection")
    def put_selection(body: Selection) -> dict:
        """The dashboard reports what you have selected: clips, songs and/or a time range."""
        return editor.set_selection(body)

    @app.post("/api/frame")
    async def check_frame(body: FrameRequest) -> dict:
        return await editor.check_frame(body.clip, body.at)

    @app.get("/api/renders")
    def list_renders() -> dict:
        editor.require_store()
        return {"renders": editor.renders(), "jobs": editor.jobs_summary()}

    @app.post("/api/renders", status_code=202)
    async def queue_render(body: RenderRequest) -> dict:
        return await editor.queue_render(body.by, body.preset)

    @app.post("/api/renders/{render_id}/cancel")
    def cancel_render(render_id: str, body: RenderAction) -> dict:
        return editor.cancel_render(render_id)

    @app.post("/api/renders/{render_id}/reveal")
    def reveal_render(render_id: str) -> dict:
        """Show the finished file in Explorer."""
        return editor.reveal_render(render_id)

    @app.post("/api/undo")
    async def undo(body: UndoRequest) -> dict:
        return _result(await editor.undo(body.by, body.override, body.project))

    @app.post("/api/redo")
    async def redo(body: UndoRequest) -> dict:
        return _result(await editor.redo(body.by, body.override, body.project))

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
                try:
                    msg = await asyncio.wait_for(client.queue.get(), PING_EVERY)
                except TimeoutError:
                    msg = {"type": "ping"}
                await ws.send_json(msg)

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
