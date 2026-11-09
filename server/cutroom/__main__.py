"""Start the Cutroom server: ``uv run --project server cutroom [--open]``."""

from __future__ import annotations

import argparse
import threading
import webbrowser

import uvicorn

from .app import create_app
from .config import HOST, RUNTIME_DIR, WEB_DIST, port_from_env
from .media.ffmpeg import find_tools
from .security import make_token, write_runtime


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="cutroom", description="Run the Cutroom server.")
    parser.add_argument("--port", type=int, default=None, help="port to listen on (default 8765)")
    parser.add_argument("--open", action="store_true", help="open the dashboard in the browser")
    args = parser.parse_args(argv)

    port = args.port or port_from_env()
    token = make_token()
    write_runtime(RUNTIME_DIR, token, port)

    # The token travels in the URL fragment, which browsers never send to servers or logs.
    url = f"http://{HOST}:{port}/#token={token}"
    print(f"Cutroom is running at http://{HOST}:{port}")
    print("Open the dashboard with this link (it contains this session's key):")
    print(f"  {url}")
    print("Press Ctrl+C to stop.")

    if args.open:
        threading.Timer(1.0, webbrowser.open, args=(url,)).start()

    tools = find_tools()
    if tools is None:
        print("FFmpeg wasn't found on PATH, so importing media won't work. Install it with: winget install Gyan.FFmpeg")
    app = create_app(token=token, port=port, web_dist=WEB_DIST, tools=tools)
    app.state.editor.open_latest()
    if app.state.editor.store is not None:
        print(f"Opened project {app.state.editor.store.name!r}")
    uvicorn.run(app, host=HOST, port=port, log_level="warning")


if __name__ == "__main__":
    main()
