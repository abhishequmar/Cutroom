# Cutroom — build plan for version 1

## Context

You want a video editor that Claude Code drives, with a browser dashboard where you watch Claude's edits land live. You can also reorder clips, trim them, adjust the frame, and lay music on up to four soundtracks. It must run on this laptop, using 960×540 proxies for preview and the 4K/8K originals only at export. The design is settled in the blueprint page (`docs/blueprint.html`). This plan turns it into a working app, built one milestone per Claude Code session.

**Decisions made**
- Trimming by dragging edges is in version 1.
- Default analysis is for mixed travel vlogs: transcript, scene detection and contact sheets all on.
- Music comes from your own files, imported from a folder.

**This laptop, as checked**

| Item | Found | Impact |
|---|---|---|
| CPU / GPU | i5-10210U, Intel UHD 620, NVIDIA MX130, 7.8 GB RAM | Quick Sync handles 4K H.264/H.265 and encodes H.264 proxies. **8K H.265 decode will likely fall back to the CPU**, so 8K proxies are slow; run them overnight. The MX130 has no video engine, so it's unused. |
| FFmpeg | 9.0.2 full build (gyan.dev) | Good. QSV support needs confirming in M4. |
| Node | 20.17 | Good for the Svelte dashboard. |
| Python | 3.10.11 (Microsoft Store) | Works, but install **uv** and let it manage Python 3.12 for the project, leaving system Python untouched. |
| git | Installed | The project gets its own repo. |

## Architecture

```
Claude Code ──stdio──> cutroom-mcp (thin) ──HTTP──> FastAPI server ──> timeline.json + versions/
                                                     │   ├─ job queue → FFmpeg / faster-whisper / librosa / PySceneDetect
Browser dashboard (Svelte) <──WebSocket + HTTP──────┘   └─ serves proxies, thumbnails, waveforms
```

- **Only the FastAPI server writes `timeline.json`.** Claude and the dashboard both send it commands. The MCP server is only a thin client that forwards to it.
- **Each command** is validated with Pydantic, applied, saved as a new version, and broadcast over the WebSocket together with an activity entry naming who made it.
- **Security:** the server only accepts connections from this laptop, checks that requests come from its own dashboard, and requires a random session token from `start.bat`.

## Project layout

Location: `E:\Claude\cutroom\`. It was moved off C: because an empty `C:\Users\hp\package.json` breaks JavaScript builds anywhere under the user folder. Sample DJI footage sits next to it in `E:\Claude\`.

```
cutroom/
  CLAUDE.md                 # spec summary + conventions, read by every session
  start.bat                 # starts server, opens browser with token
  .mcp.json                 # registers cutroom-mcp with Claude Code
  server/  (Python, uv)
    cutroom/app.py          # FastAPI app, routes, websocket hub
    cutroom/models.py       # Pydantic: Timeline, Clip, Crop, Soundtrack, MusicItem, Activity
    cutroom/commands.py     # command handlers (move_clip, trim_clip, set_crop, place_music…)
    cutroom/store.py        # load/save timeline.json, versions/, undo
    cutroom/jobs.py         # one-at-a-time queue, below-normal priority, resumable
    cutroom/media/ffmpeg.py # probe, proxies, thumbnails, filmstrips, waveforms, stills, render
    cutroom/media/analysis.py  # faster-whisper, PySceneDetect, librosa, contact sheets
    cutroom/security.py     # token + origin checks
    cutroom_mcp/server.py   # MCP tools → HTTP calls to the server
    tests/
  web/  (Svelte + Vite + TypeScript)
    src/lib/api.ts, ws.ts, store.ts
    src/lib/player/         # A/B video players, audio master clock, Web Audio mixer
    src/components/         # MediaBin, Viewer, CropBox, Timeline, VideoTrack, AudioTrack, Soundtrack, Inspector, ActivityFeed, RenderQueue, FolderPicker
  projects/<name>/          # per project: timeline.json, versions/, cache/ (proxies, thumbs, waves, analysis)
```

## Milestones

Run each in its own Claude Code session. Each ends with tests passing and a commit.

| # | Milestone | Done when |
|---|---|---|
| M1 | **Setup**: repo, uv project, Vite app, `CLAUDE.md`, `start.bat`, security token | `start.bat` opens a "Cutroom is running" page and requests without the token are refused |
| M2 | **Timeline model**: Pydantic schema (crops as fractions, in/out, `setBy`, `speech`, soundtracks, ducking), store with versions and undo | Unit tests cover valid/invalid timelines, undo, and version history |
| M3 | **Commands + live updates**: every command in `commands.py`, activity log, WebSocket broadcast | Applying a command over HTTP updates a second connected client instantly |
| M4 | **Import + proxies**: folder picker served by the server, probe, 960×540 H.264 proxies with a keyframe every 12 frames, thumbnails, filmstrips, song waveforms; QSV with CPU fallback; job queue with progress | Importing a sample folder produces playable proxies. Record a speed benchmark for 4K and 8K. |
| M5 | **Analysis**: faster-whisper small (int8, CPU) transcript with word timings, silence map, speech flags, PySceneDetect on proxies, contact sheets, librosa tempo/beats/bars | `get_analysis` returns compact JSON plus a contact-sheet image path for each clip |
| M6 | **MCP server**: all reading, video, music and output tools from the blueprint, plus `get_selection` | In Claude Code, "build a first cut" changes the timeline through tools only |
| M7 | **Dashboard shell + media bin**: layout matching the mockup, Video/Music tabs, proxy progress states, activity feed | The dashboard mirrors the server state live |
| M8 | **Player**: two video elements swapped at cuts, Web Audio master clock with drift correction, transport, timecode | Playing across five cuts has no visible gap, and stays in sync over 60 s |
| M9 | **Video timeline**: ruler, seek, drag to reorder, **edge trimming** with snapping, Claude-edit highlights, lock while Claude edits | Reorder and trim from the UI appear in `timeline.json` and the activity feed |
| M10 | **Frame box**: crop box, 16:9 / 9:16 / 1:1 / 4:5 formats, Output view, sharpness warning, full-res frame check | A crop made on the proxy matches the full-res still pulled from the original |
| M11 | **Soundtracks**: clip audio track, up to 4 music tracks, place/move/trim songs, volume, mute, ducking, beat markers, Web Audio preview mix | The preview mix follows volume, mute and ducking changes live |
| M12 | **Export**: build an FFmpeg filter graph from the timeline (trim, crop + scale, concat, amix, sidechain ducking, fades), QSV encode with fallback, render queue, Windows notification on finish | A 5-clip sequence with 2 soundtracks exports correctly at 3840×2160 |
| M13 | **Hardening**: reconnect after sleeping tab, error messages, Claude/you conflict cases, token-light analysis summaries | The full workflow in Verification below passes end to end |

M1–M3 and M7 are routine work; run them on Sonnet. M8, M9, M11 and M12 hold the hard parts (playback sync, trimming logic, filter graphs); run those on the stronger model.

## Key technical choices

- **Proxy command, starting point:** scale to 540p, `h264_qsv` (fallback `libx264 -preset veryfast`), GOP 12, AAC 128k audio, plus a 16 kHz mono WAV for speech-to-text.
- **8K strategy:** probe decode speed in M4. If CPU-only 8K is slower than about 5× real time, queue 8K proxies overnight and show thumbnails meanwhile.
- **Analysis for Claude stays compact:** text summaries first (scenes, quotes, silences, beats), and contact-sheet images only on request, to keep editing sessions light on tokens.
- **Music moves by time, not by clip.** After a big reorder, Claude re-aligns music and logs it.
- **Claude respects your edits.** Clips you set by hand (`setBy: you`) are skipped by Claude unless you ask.

## Risks

1. **8K H.265 on this CPU.** Proxies and export will be slow. Mitigated by the overnight queue and the M4 benchmark.
2. **Gapless, in-sync browser playback.** Mitigated by the A/B players and audio master clock. Preview may be off by one frame; export is exact.
3. **8 GB memory.** Run one job at a time, close other tabs during renders, and use the small Whisper model.

## Verification (end to end)

1. Run `start.bat` to open the dashboard, then import a folder with two 4K clips, one 8K clip and two songs.
2. Wait for the proxy and analysis jobs to finish, and confirm progress shows in the bin.
3. In Claude Code, ask for "a 45-second travel cut with music." Watch the clips, trims and soundtrack appear live.
4. By hand: reorder a clip, trim an edge, reframe to 9:16, mute M2, and turn on ducking for M1. Confirm each appears in the activity feed and can be undone.
5. Ask Claude to "tighten it." Confirm it leaves your reframed clip alone.
6. Pull a full-res still and check that the crop matches.
7. Queue the export, then check the output's resolution, length, audio ducking under speech, and the Windows notification.
8. Run the test suite for each milestone:
   - Server: `uv run pytest`
   - Dashboard: `npm run check`

## Before M1

Install uv:

```
winget install astral-sh.uv
```

Have a small sample folder ready with 3–5 short clips (including one 8K if you have it) and 2 songs.
