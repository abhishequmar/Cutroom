# Cutroom

A video editor that Claude Code drives. Claude edits a timeline through MCP tools; the user watches every edit land live in a browser dashboard, and can reorder, trim, reframe and mix music by hand. Built for a low-spec Windows laptop (i5-10210U, Intel UHD 620, 8 GB RAM).

- Full build plan and milestones: `docs/plan.md`
- Product blueprint with an interactive UI mockup: `docs/blueprint.html`

## Architecture rules (do not break these)

- **The FastAPI server is the only writer of `timeline.json`.** The dashboard and the MCP server send it commands. `cutroom_mcp` is a thin HTTP client; it never touches project files.
- Every command is validated (Pydantic), applied, saved as a new version, and broadcast over the WebSocket with an activity entry naming who made it (`you`, `claude`, `app`).
- Commands address clips and songs **by ID, never by position**.
- **Crops are fractions** of the frame (`x, y, w, h` in 0–1), so they apply equally to the 960×540 proxy and the original.
- **Music is placed by time** on soundtracks, not attached to clips. No overlaps on one soundtrack; up to 4 soundtracks.
- Anything with `setBy: "you"` is left alone by Claude unless the user asks.
- The preview only ever plays proxies. Originals are read only by FFmpeg for stills and the final export.
- One background job at a time, at below-normal priority.

## Security (local server with file access)

- Bind to `127.0.0.1` only.
- Every `/api` request and WebSocket must pass the Host check, the Origin check (if an Origin is sent) and the session token. See `server/cutroom/security.py`.
- The token is generated at each start and written to `.runtime/token`. The browser gets it in the URL fragment (`#token=…`), never in a query string. HTTP sends it as `X-Cutroom-Token`; the WebSocket sends it as the second subprotocol (`["cutroom", token]`).

## Layout

```
start.bat            build dashboard if needed, start server, open browser
server/              Python 3.12 via uv (pinned in server/.python-version)
  cutroom/           FastAPI app: config, security, app, models, store, commands, editor, hub,
                     library (media bin), jobs (prep queue), folders (import picker), media/ (probe, ffmpeg),
                     selection (dashboard selection), stills (full-res frame checks),
                     framing (fitting crops to the format), renders (export queue + runner), notify (Windows toasts),
                     media/export (pure export commands and mix graph), errors (validation errors as sentences)
  cutroom_mcp/       MCP server for Claude Code: connection (HTTP + token), server (tools), views
  tests/             pytest
web/                 Svelte 5 + Vite 5 + TypeScript dashboard
  src/lib/api.ts     token handling, fetch wrapper, media cookie (startMediaSession)
  src/lib/live.svelte.ts  the server state mirrored over the WebSocket (state/change/media/renders), reconnects, actions (by "you")
  src/lib/ui.svelte.ts    dashboard-only state (bin tab, selected media, picked clip/song/soundtrack); format.ts, status.ts, peaks.ts are pure helpers
  src/lib/edit.ts    pure timeline-editing maths (drop index, ripple trim + snapping, what an edit changed), tested with vitest
  src/lib/claude.svelte.ts  highlights Claude's edits and holds the short "Claude is editing" lock
  src/lib/marks.svelte.ts  reactive analysis marks per item: scenes/speech of videos, bars/tempo of songs
  src/lib/mix.ts     pure preview-mix maths (fades, speech on the timeline, duck envelope, track gain); music.ts pure song
                     editing (place, move, trim, snapping, commands); both tested with vitest
  src/lib/desk.svelte.ts  the mixing desk: volume drafts, audio edits in flight (`audio` = what you hear and see)
  src/lib/player/    segments.ts (pure clip maths), clock.ts (AudioContext master clock), player.svelte.ts (A/B engine),
                     mixer.ts (music voices on the same clock)
  src/components/    AppBar, MediaBin, FolderPicker, Viewer, CropBox, FrameCheck, Inspector, ActivityFeed,
                     TimelineView (reorder, trim, zoom), TrackHeads (M / Duck / volume), MusicLanes (songs),
                     SongPanel (picked song in the Inspector), ExportPanel (export queue, from the app bar)
projects/<name>/     user projects (gitignored)
docs/                plan and blueprint
.mcp.json            registers cutroom-mcp with Claude Code (stdio)
```

## Commands

```bash
# run everything (builds web/dist on first run; `start.bat rebuild` forces a rebuild)
start.bat

# server only
uv run --project server cutroom            # add --open to launch the browser
# a separate session that leaves your projects and token alone (checks, demos)
CUTROOM_PROJECTS_DIR=... CUTROOM_RUNTIME_DIR=... CUTROOM_PORT=8766 uv run --project server cutroom
uv run --project server pytest

# dashboard dev server with hot reload (proxies /api to the running server on :8765)
cd web && npm run dev
cd web && npm run check                    # svelte-check type checking
cd web && npm test                         # vitest: pure helpers in src/lib/*.test.ts
cd web && npm run build
```

## Server API (all under `/api`, token required)

- `POST /commands` `{"by": "you"|"claude"|"app", "commands": [{"type": "move_clip", ...}], "label"?}`: one or more commands applied as **one version and one undo step**. All or nothing. Command types live in `cutroom/commands.py`: `add_clip, move_clip, trim_clip, set_crop, set_speed, remove_clip, set_format, add_soundtrack, remove_soundtrack, place_music, move_music, trim_music, remove_music, set_mix, set_ducking`. JSON fields are camelCase (`fadeIn`, `amountDb`); `set_mix` takes `track: "clipAudio"` for clip audio.
- The result of `POST /commands` adds `created`: IDs the commands made (`c…`, `m…`, `i…`), in timeline order.
- `POST /undo`, `POST /redo` `{"by", "override"?}` · `GET /timeline` · `GET /timeline/versions/{n}` · `GET /activity?since=N` · `GET /state`
- **Media bin:** `GET /folders?path=` (import picker; no path = roots) · `POST /media/import {"paths": [files or folders], "recursive"?}` · `GET /media` · `GET /media/{id}` · `POST /media/{id}/retry`. Media IDs are `v1…` (video) and `s1…` (song); the timeline's `source` is a media ID, and `add_clip`/`place_music` check it exists, is the right kind, and that in/out fall inside the file (`out` defaults to the end).
- **Prepared files** are served at `/media/<project>/<id>/<file>` (proxy.mp4, thumb.jpg, filmstrip.jpg, peaks.json, speech.wav; songs: audio.m4a, peaks.json). They need the media cookie, set by `POST /api/session` (HttpOnly, SameSite=Strict), because `<video>`/`<img>` can't send the token header. Each item's `files` lists the URLs that exist.
- WebSocket also sends `media` messages (`items`, `jobs`) as prep progresses; `state` includes `media` and `jobs`.
- **Analysis:** `GET /analysis` (one row per item: status, speech, scene count, opening words, tempo) · `GET /media/{id}/analysis?words=&beats=` (compact: transcript segments, speech ranges, silences, scenes, and `contactSheet` with an absolute `path` Claude can read plus `url` and `[seconds, scene]` per numbered frame; songs: tempo, bars, bar energy, loudest stretch, quiet sections). Not ready yet returns 200 with `status` and `message`. Each item carries `analysis: {status: waiting|working|ready|failed|off, step, progress, error, speech}`; `POST /media/{id}/retry` re-queues a failed analysis.
- **Selection:** `PUT /selection {"clips"?, "songs"?, "range"?: {start, end}}` (the dashboard reports what you selected; kept in memory, cleared on project switch) · `GET /selection` resolves it against the timeline (timeline and source times, clips under the range).
- **Frame check:** `POST /frame {"clip", "at"?}` (seconds into the clip, default its middle) pulls one still from the **original** with the crop applied, writes `cache/<id>/still-<clip>-<ms>.jpg` (+ `-view.jpg`, ≤1568 px), and reports `cropPixels`, `scale` against the format and a `warning` above 1.25×. Keeps the newest 12 per media item.
- **Exports:** `POST /renders {"by", "preset"?: "full"|"half"}` (202; queues the current version; 422 with no clips or a missing original) · `GET /renders` (newest first) · `POST /renders/{id}/cancel {"by"}` · `POST /renders/{id}/reveal` (shows the file in Explorer). WebSocket `renders` messages (`renders`, `jobs`) as they progress; `state` includes `renders`; `jobs.rendering` counts exports queued or running (`jobs.pending` and `jobs.current` are media only).
- `GET /projects` · `POST /projects {"name", "format"?}` (creates and opens) · `POST /projects/open {"name"}`. The server opens the most recently edited project at startup.
- Commands and undo from `claude` that touch something `setBy: "you"` (or undo your edit) are refused with 422 unless they send `"override": true`, which Claude sends only when the user asked.
- Errors are `{"error": "<plain sentence>"}`: 422 refused command, 409 no project open or the project changed, 404 unknown project, 500 for a bug (also a sentence, logged). Validation errors are rewritten by `errors.py` ("Command 1 (add_clip): in must be 0 or more.").
- `POST /commands`, `/undo` and `/redo` take an optional `project`; if another project is open now they are refused with 409 and nothing changes. The MCP server sends the project Claude last read; the dashboard sends the one it shows.
- WebSocket `/api/ws` sends `hello`, then `state` (project, timeline, last 50 activity entries, undo/redo), then a `change` per version (`entry`, `timeline`, `undo`, `redo`) in version order, and `{"type": "ping"}` after 15 s of quiet. Switching project sends a fresh `state`. Clients send nothing; edits go over HTTP.

## MCP server (M6)

- `cutroom_mcp` (MCP Python SDK **2.x**: `mcp.server.mcpserver.MCPServer`, not v1's FastMCP). Run by Claude Code from `.mcp.json`: `uv run --quiet --project server cutroom-mcp`, stdio.
- Reads `.runtime/server.json` and `.runtime/token` (`CUTROOM_RUNTIME_DIR` overrides) and re-reads them after a refused or failed call, so restarting Cutroom doesn't need Claude Code restarted. Media files (contact sheets, stills) come over HTTP with the media cookie.
- Every edit is sent as `by: "claude"`. Server errors reach Claude as tool errors with the server's sentence.
- Tools: reading `list_media, get_analysis (words, contact_sheet), get_music_analysis (beats), get_timeline, get_activity, get_selection`; video `add_clip, move_clip, trim_clip, set_crop, remove_clip, set_format`; music `add_soundtrack, remove_soundtrack, place_music, move_music, trim_music, set_mix, set_ducking, remove_music`; `edit_timeline` (several commands, one undo step); `undo, redo`; `check_frame` (returns the still as an image); export `queue_render (preset), get_renders, cancel_render`; `list_projects, open_project, create_project, import_media`. Write tools take `override` (only when the user asked).
- Results are compact JSON (`views.py`): times rounded to 0.01 s, defaults left out. Write results give `version`, `did`, `created`, `duration`, and `userChangedFirst` when the user edited since Claude last read the timeline.
- `set_crop` fits the frame to the format (`framing.snap_crop`): give `w` or `h` and the other follows; neither gives the largest centred frame; x/y default to centred and are kept inside the shot.
- Tests (`tests/test_mcp.py`) drive the tools through the SDK's in-process client against the real app via `TestClient`.

## Player (M8)

- Two `<video>` elements in the Viewer: the active one shows the clip under the playhead, the standby is paused on the next clip **0.25 s before its in-point** and starts playing (hidden, gain 0) that far before the cut, so the swap shows a frame that is already flowing. A clip whose in-point is under 0.25 s can't preroll and may hold one frame at its cut.
- Time comes from `Clock` (AudioContext `currentTime`, smoothed with `performance.now`; falls back to `performance.now` without audio). Each frame the playing elements are nudged onto it by playback rate (start past 35 ms of drift, stop within 10 ms, at most ±10 %), or seeked when more than 0.3 s off. The clock holds while the active video loads or seeks. Play pins the clock to where the video actually started.
- Clip audio runs element → per-element gain (only the on-screen one is heard) → clip-audio gain (`clipAudio` volume/mute) → output. Music joins the same context (see Soundtracks).
- Debug: open the dashboard with `?debug` (before `#token=…`) to get `window.cutroomPlayer` with `stats` (drift, rate, swaps, seeks, stalls).
- Rollup once tree-shook a guard on an object literal's field (`pending` looked always-null because writes went through Svelte's compiled private fields). Keep mutable per-element state in classes.
- Results of the 60 s, five-cut check are in `docs/benchmarks.md`.

## Timeline (M9)

- The video track has no gaps, so trims ripple: a clip's start stays put and only its length changes. Edges stop at the ends of the source and leave at least 0.2 s.
- Trim edges snap within 8 px to the playhead, scene changes and speech edges of the source (from its analysis), the ends of the shot, and song edges; Shift trims freely, otherwise edges land on whole frames. Handles sit inside each clip so the end of one and the start of the next never overlap at a cut.
- Drag a clip to reorder (sends `move_clip` by ID); Alt + ← → moves the focused clip, Delete removes it; Q / W trim the start / end of the clip under the playhead to it.
- While a request is in flight the dashboard draws the edit it sent (`pending`), until the next version arrives or the server refuses it, so nothing jumps back.
- Each `claude` version locks editing for 2.5 s (a run of edits keeps it locked) and highlights the clips and songs it changed (`changedIds`; a reorder flags only the clips that moved). Play and seek still work. Undo, Redo and Add to end wait too.
- Zoom: Fit to Ctrl + scroll / + − up to 320 px/s. The fit scale grows with the edit but doesn't shrink after each trim (Fit resets it), so clips don't jump under the pointer.
- The picked clip or song is sent with `PUT /selection` for Claude's `get_selection`.

## Soundtracks (M11)

- **Mixer** (`player/mixer.ts`): each song within 3 s of the playhead gets its own `<audio>` element streaming `audio.m4a` (nothing decoded whole), element → gain → output on the player's AudioContext. Each frame the player calls `mixer.update(t, running)`: songs under the playhead play and are nudged onto the clock like the videos (start past 40 ms, stop within 15 ms, seek past 0.3 s); upcoming ones wait cued, starting 0.2 s early at gain 0. While the video loads, songs pause.
- **Levels** come from `desk.audio`, so a slider you are dragging, a mute in flight or Claude's change is heard on the next frame: song gain = fade × track volume (0 if muted) × ducking. Clip audio is the existing master gain, also read from the desk.
- **Rules the export (M12) matches** (`mix.ts`): fades are linear; music past the end of the video also fades out over the last 2 s of the video; ducking lowers a track by `amountDb` under speech, where speech is each clip's analysis speech ranges mapped onto the timeline (whole clip when only its `speech` flag is known), gaps under 1 s bridged, dipping 0.2 s before the words and recovering over 0.6 s, interpolated in dB. **Nothing ducks while clip audio is muted or at 0.**
- **Editing** (by `you`): track heads have M, Duck and a volume slider (sent as one `set_mix` on release) and × to remove a soundtrack; **+ Add soundtrack** in the timeline bar. Drag a song sideways to move it, up/down onto another soundtrack (dropping on an overlap is refused and shown red); its start or end snaps within 8 px to cuts, the playhead and other songs' edges, else whole frames. Drag its edges to trim: the start edge moves start and in-point together (`trim_music` + `move_music` in one edit, ordered so nothing overlaps in between, fades shortened if they no longer fit); edges stop at the file ends and neighbours and snap to the song's own bars too. Alt + ← → nudges 0.5 s (Shift: a frame), Alt + ↑ ↓ moves to the next soundtrack, Delete removes.
- **Placing:** a song picked in the bin gets **Place at playhead on M…** in the Inspector: the picked soundtrack (click a lane or head), else the first, else a new one in the same edit (the client predicts the server's next `m` ID). If a song is in the way it goes after it.
- **Drawn:** waveform for the in–out part (height follows volume), faint bar lines from the song's analysis, fade ramps, duck stripes where ducking applies, hatched red past the end of the video. Clip audio shows each clip's waveform. Clip trims also snap to the bars of audible songs.
- **Inspector** for a picked song: soundtrack, start/end, part of the song, tempo and bar length, fade in/out, ducking amount (−6 to −24 dB), End with the video, Remove.
- Debug: `cutroomPlayer.stats.music` has `levels` (gain per item), `duck` (depth at the playhead), `drift`, `voices`, `seeks`. Results of the live mix check are in `docs/benchmarks.md`.

## Hardening (M13)

- **Staying connected** (`live.svelte.ts`): the server pings quiet sockets every 15 s; the dashboard replaces a socket that has heard nothing for 40 s, checks again at once when the tab is shown (`visibilitychange`, `pageshow`) or the network returns (`online`), and shows "Reconnecting…" straight away on `offline`. Retries restart from 1 s. Playback pauses when the tab is hidden. Checked by taking headless Edge offline for 45 s while Claude edited: before, the dead socket kept saying "Live"; now it reconnects 0.5 s after the network is back and shows the edit.
- **Edits never hang on a dead socket:** the HTTP answer to `/commands`, `/undo`, `/redo` is the same change the socket broadcasts, and the dashboard applies it straight away; the socket's copy is ignored (`version <=` check). A jump in versions fetches the skipped activity (`/activity?since=`).
- **You and Claude:** the format has `setBy` too, so Claude can't switch away from a format you chose (or refit your frames that way) without `override`. Edits carry their project (above), so neither side edits a project the other just opened. A batch that touches anything of yours is refused whole, naming it.
- **Token-light reading:** `list_media` says once what every video or song shares (`allVideos`, `allSongs`: size, fps, sound, prep, analysis); `get_analysis` takes several IDs (`{"items": [...]}`) and reports the contact sheet as one line until `contact_sheet=true` (then `columns` and `frames` only, with the image). Defaults and nulls stay out (`views.py`).
- The full Verification from `docs/plan.md` was run end to end; results are in `docs/benchmarks.md`.

## Export (M12)

- **Two passes, flat memory** (`media/export.py`, pure; `renders.py` runs it): one segment per clip from the original (trim, crop, scale, H.264, no B-frames, plus a WAV of its sound of exactly the same length), then a final pass that joins the segments by stream copy (concat demuxer), joins the clip sound, mixes every soundtrack and encodes AAC 256k. Segments go to `exports/.work/<id>/` and are deleted after; the film is `exports/<project>-v<version>-<W>x<H>.mp4` (never overwritten: `-2`, `-3`…), written as `.part.mp4` and renamed.
- **Timing:** the export runs at the sequence's `format.fps` (29.97 → exactly 30000/1001). Clip boundaries are rounded to whole frames on the timeline (`frame_spans`), so length = frames / fps and cuts don't drift. A clip running to the very end of its file can come out a frame short; its sound is cut to match (`outpoint`). The format defaults to 25 fps; the Export panel warns when every clip shares another rate and offers to switch.
- **Exact in-points on Quick Sync:** FFmpeg's own accurate seek is three frames early when Quick Sync decodes (DJI HEVC 10-bit). Segments seek with `-ss … -copyts -start_at_zero` and cut with a `trim` filter on the file's timestamps; this lands on the right frame on GPU and CPU.
- **Picture:** Quick Sync decodes, crops and scales on the GPU (`vpp_qsv cx/cy/cw/ch/w/h`), `setparams` tags BT.709 (vpp_qsv otherwise writes "reserved" primaries). Rotated clips: the crop is mapped into stored orientation (`stored_crop`), cropped and scaled sideways, then turned upright on the CPU. A crop whose shape is more than 2 % off the format is fitted with black bars (`fit_inside`, same tolerance as `frame.ts`), never stretched. Bitrate 0.16 bits/pixel/frame (about 40 Mbit/s at 4K 29.97). If Quick Sync fails twice on a segment the whole export restarts on libx264 (segments must share an encoder to join by copy) and `note` says why. `CUTROOM_ENCODER=cpu|qsv` forces one.
- **Sound** follows `mix.ts` exactly: each song is one `volume` expression of timeline time (fades × track volume × `pow(10, amountDb·depth/20)`, past-end fade), evaluated every 480 samples; tests evaluate the expressions in Python against a line-for-line port of `fadeGain`/`duckDepth`. Muted or silent tracks and songs starting after the video are left out. A limiter (−0.2 dBFS, latency-compensated) only catches peaks the sum pushes over full scale. Ducking uses the speech analysis available when the export runs.
- **Queue:** renders run on the job queue (one job at a time, below-normal priority) after everything else is done, so ducking sees finished analyses. The record keeps the version it exports. Cancel kills FFmpeg; Cutroom stopping mid-export queues it again for the next start. Finished or failed exports show a Windows toast (PowerShell WinRT, click opens the file; `CUTROOM_NOTIFY=off`, tests set it).
- **Dashboard:** **Export…** in the app bar opens the panel (Full / Half size, Queue export, the list with progress, Cancel, Show in folder); a chip shows "Exporting · N%" or "Export queued".

## Clip speed

- `Clip.speed` (0.1–12, default 1). `in`/`out` stay source seconds; the clip lasts `(out - in) / speed` on the timeline (`Clip.duration` server side, `clipLength` in `web/src/lib/speed.ts`). Never measure a clip as `out - in` on the timeline.
- `set_speed {clip, speed}` command and MCP tool. Trims keep the speed; a timeline drag of `d` moves the edge `d × speed` through the source, on timeline frames.
- A clip not at 1× has **no sound** in preview and export (silence segment, left out of speech/ducking).
- Export: `setpts=(PTS-STARTPTS)/speed` before `fps=`, so 100 fps at 0.25× (or 50 fps at 0.5×) on a 25 fps sequence uses every source frame once. The Inspector marks that speed with ✦ (`smoothSlowMo`).
- Preview: each element plays at `speed × drift nudge`; drift is measured in timeline seconds; the preroll before a cut is `0.25 s × speed` of source.

## Frame box (M10)

- The Viewer has a **Frame** view (the whole shot, with the orange crop box over the clip under the playhead) and an **Output** view (the crop filling the format's frame, as the export shows it). Layout is `win` (what's visible) holding `pic` (the whole shot); both A/B videos live in `pic`, so Output view is only CSS on the proxy, nothing is re-encoded.
- The box keeps the format's shape in pixels (`h = w · srcW / (srcH · outW/outH)`). Drag to move (the centre snaps to the middle within 8 px; Shift moves freely), drag a corner to resize from the opposite corner, double-click for the largest frame, arrow keys nudge 1 % (Shift 5 %) and a run of presses is sent as one edit. Each drag sends one `set_crop` by `you`; the box draws the draft until that version arrives, like the timeline's `pending`.
- **Format** buttons send `set_format` with the 4K-class sizes. The server refits every clip's crop to the new shape keeping its centre and zoom (`framing.refit`), so 16:9 → 9:16 → 16:9 comes back to the same frame unless it hit the edge of the shot. `setBy` is left as it was. `add_clip` without a crop gets the largest centred frame of the format (`framing.full_crop`). Commands get each source's upright size from `library.facts()`.
- A crop whose shape doesn't match the format is shown with bars in Output view; the export does the same (fit, not stretch).
- Sharpness: `scale = max(outW / cropPxW, outH / cropPxH)`, soft above 1.25× (same as `stills.SOFT_SCALE`). Shown in the Inspector and as an UPSCALED badge on the stage. **Check full-res frame** pulls a still at the playhead (when it's on that clip, else the clip's middle) and opens it with the report.
- Checked on the sample: a crop made on the rotated 8K clip's proxy against the still from the original: SSIM 0.92 (0.70 for a mirrored control).

## Analysis (M5)

- `cutroom/media/analysis.py`: pure helpers on top, heavy work (faster-whisper, PySceneDetect, OpenCV, librosa) below, run as `python -m cutroom.media.analysis` by the job queue at below-normal priority, so Whisper's memory is freed after each clip and a job can be killed. It prints `@progress <0-1> <step>` lines and writes `cache/<id>/analysis.json` (+ `contact.jpg`; `transcript.json` caches the slow part).
- Queue: songs are analysed right after their prep; videos after every proxy is made.
- Whisper `small`, int8, 4 threads, VAD on, beam 2; it gets the 16 kHz samples directly (faster-whisper's PyAV decoder is skipped: it breaks on newer PyAV). Doubtful segments (Whisper inventing words over wind) are dropped.
- Clip `speech` flags follow the analysis: set in the same version as every edit, and an `app` version updates clips already on the timeline when an analysis lands.
- Env: `CUTROOM_ANALYSIS=off`, `CUTROOM_TRANSCRIBE=off` (tests set this; no 480 MB model download), `CUTROOM_WHISPER_MODEL`.

## Media prep (M4)

- `projects/<name>/media.json` is the bin; `cache/<id>/` holds prepared files, written as `*.part.*` and renamed when whole. On start, anything incomplete is queued again.
- Queue order: thumbnails from originals first, then proxies up to 4K, then anything larger.
- Proxies: fit 960×540 (540×960 portrait), H.264, keyframe every 12 frames, AAC 128k, plus a 16 kHz mono WAV for M5. **Quick Sync works on this laptop only through a DXVA2 child device** (`-init_hw_device qsv=qs:hw_any,child_device_type=dxva2`); the D3D11 route fails with "Could not create the texture". Rotated clips are turned upright in the proxy (GPU scales, FFmpeg `transpose` turns the 540p frame; `vpp_qsv transpose` is unreliable on this GPU), so crops are fractions of the upright frame. Quick Sync gets a second try, then libx264; the reason lands in `prep.note`. `CUTROOM_ENCODER=cpu|qsv` forces one.
- Thumbnails come from the original: the embedded preview still when there is one (DJI, 0.2 s), else a keyframe.
- Speeds are in `docs/benchmarks.md`.

## Conventions

- Python: type hints everywhere, small modules, pure functions where possible so they are testable without FFmpeg.
- Svelte 5 runes (`$state`, `$derived`, `$props`). Colours as CSS custom properties, dark-first with a light theme.
- Keep the dashboard light: one decoding video element at a time (two only for gapless cuts), thumbnails and pre-drawn waveforms elsewhere.
- User-facing copy: plain, active voice, names things the way an editor would.

## Milestone status

- [x] M1 Setup: repo, uv project, Vite app, start.bat, security token
- [x] M2 Timeline model and store
- [x] M3 Commands and live updates
- [x] M4 Import and proxies
- [x] M5 Analysis
- [x] M6 MCP server
- [x] M7 Dashboard shell and media bin
- [x] M8 Player
- [x] M9 Video timeline with reorder and trimming
- [x] M10 Frame box
- [x] M11 Soundtracks
- [x] M12 Export
- [x] M13 Hardening
