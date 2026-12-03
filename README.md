# Cutroom

A video editor that [Claude Code](https://claude.com/claude-code) drives. You ask Claude for an edit, and it changes the timeline through MCP tools. Each edit shows up live in a browser dashboard, where you can also reorder, trim and reframe clips and mix music by hand. When the cut is ready, Cutroom exports it with FFmpeg, up to 4K.

Cutroom runs entirely on your own machine. It is built for, and tested on, a low-spec Windows laptop: an i5-10210U with Intel UHD 620 graphics and 8 GB of RAM.

## What it does

- **Media bin:** import videos and songs. Cutroom makes a light 960×540 proxy of each video for smooth preview and reads the originals only when it exports.
- **Analysis:** speech transcripts (faster-whisper), scene changes (PySceneDetect), and the tempo and bars of each song (librosa), so Claude can cut on words, shots and beats.
- **Timeline:** gapless clips that you drag to reorder, edge trims that snap to useful points, clip speed, and up to 4 music soundtracks with fades and ducking under speech.
- **Frame box:** crop each shot for 16:9, 9:16 or square, with a check that pulls a full-resolution still and warns when a crop will look soft.
- **Export:** one segment per clip on Quick Sync (or the CPU), then a join and a sound mix that matches the preview.
- **You and Claude:** every edit is recorded with who made it, and undo and redo work for both of you. Claude leaves alone anything you set yourself unless you ask it to change it.

## Requirements

| Tool | Version | Install (Windows) |
|---|---|---|
| Windows | 10 or 11 | Written and tested on Windows only (`start.bat`, Quick Sync, toast notifications) |
| [uv](https://docs.astral.sh/uv/) | any recent | `winget install astral-sh.uv` |
| [Node.js](https://nodejs.org) | 20 or newer | `winget install OpenJS.NodeJS.LTS` |
| [FFmpeg](https://www.gyan.dev/ffmpeg/builds/) | 7 or newer, *full* build | `winget install Gyan.FFmpeg`, then check `ffmpeg` and `ffprobe` both run in a new terminal |
| [Claude Code](https://claude.com/claude-code) | latest | Only needed if you want Claude to edit for you |

uv downloads the right Python (3.12) for you, so you don't need to install Python yourself.

FFmpeg must be on your `PATH`. Alternatively, set `CUTROOM_FFMPEG_DIR` to the folder that contains `ffmpeg.exe` and `ffprobe.exe`. Quick Sync hardware encoding needs an Intel GPU. Without one, Cutroom falls back to the CPU on its own.

## Setup

```bash
git clone https://github.com/abhishequmar/Cutroom.git
cd Cutroom
start.bat
```

The first run of `start.bat`:

1. installs the dashboard's packages and builds it into `web/dist` (once),
2. lets uv create the Python environment and install the server's dependencies (once, which takes a few minutes),
3. starts the server on `http://127.0.0.1:8765` and opens the dashboard in your browser.

After that, `start.bat` starts in seconds. If you change code under `web/`, run `start.bat rebuild`.

The first time a video is analysed, faster-whisper downloads its `small` speech model (about 480 MB).

### First project

1. In the dashboard, click **New project**, then **Import…** in the media bin to add a folder of clips and songs.
2. Wait while thumbnails, proxies and analysis are made. Progress shows in the media bin.
3. Add clips to the timeline, or ask Claude to (see below).
4. Click **Export…** in the app bar to queue the film. It is written to `projects/<name>/exports/`.

## Editing with Claude Code

The repo includes `.mcp.json`, which registers the `cutroom` MCP server with Claude Code. Keep Cutroom running (`start.bat`) and, in another terminal:

```bash
cd Cutroom
claude
```

The first time, approve the `cutroom` MCP server when Claude Code asks. Then ask for edits in plain words, for example:

> Make a 30-second vertical cut of the beach clips, cutting on the beat of the first song, and duck the music under speech.

Claude's edits appear on the dashboard as it makes them. You can undo any of them, or change them by hand.

If you restart Cutroom, you don't need to restart Claude Code. The MCP server picks up the new session token by itself.

## Security

Cutroom is a local server with access to your files, so it is locked down:

- It listens on `127.0.0.1` only.
- Every API call needs a session token, which is generated fresh at each start. The browser gets it in the URL fragment (`#token=…`), and Claude Code reads it from `.runtime/token`.
- Requests from other sites are rejected by a Host and Origin check.

`.runtime/` and `projects/` are in `.gitignore`, so your token and media never get committed.

## Settings

All settings are optional environment variables:

| Variable | What it does |
|---|---|
| `CUTROOM_PORT` | Port to listen on (default `8765`) |
| `CUTROOM_PROJECTS_DIR` | Where projects are kept (default `projects/`) |
| `CUTROOM_RUNTIME_DIR` | Where the token and server info go (default `.runtime/`) |
| `CUTROOM_FFMPEG_DIR` | Folder with `ffmpeg` and `ffprobe`, if they aren't on `PATH` |
| `CUTROOM_ENCODER` | `qsv` or `cpu` to force an encoder |
| `CUTROOM_ANALYSIS` | `off` skips all analysis |
| `CUTROOM_TRANSCRIBE` | `off` skips speech transcription (no model download) |
| `CUTROOM_WHISPER_MODEL` | Whisper model to use (default `small`) |
| `CUTROOM_NOTIFY` | `off` turns off Windows notifications when an export finishes |

## Development

```bash
# server only (add --open to launch the browser)
uv run --project server cutroom

# dashboard with hot reload; proxies /api to the server on :8765
cd web && npm install && npm run dev

# tests
uv run --project server pytest
cd web && npm run check && npm test
```

Layout:

```
start.bat      launcher
server/        Python (FastAPI) server, media prep and export: cutroom/
               MCP server for Claude Code: cutroom_mcp/
               tests: tests/
web/           Svelte 5 + Vite + TypeScript dashboard
docs/          build plan, UI blueprint, benchmarks
projects/      your projects (not committed)
```

The architecture rules, API reference and design notes are in [`CLAUDE.md`](CLAUDE.md). The milestone plan is in [`docs/plan.md`](docs/plan.md), and performance numbers are in [`docs/benchmarks.md`](docs/benchmarks.md).
