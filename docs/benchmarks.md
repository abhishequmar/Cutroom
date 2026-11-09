# Proxy speed on this laptop

Measured 2026-11-09 for M4 on the i5-10210U / Intel UHD 620 laptop, FFmpeg 9.0.2 (gyan.dev full build), mains power, nothing else running. Footage: the 16 DJI clips in `E:\Claude\` (one 4K, fifteen 8K, all HEVC Main 10 at 29.97 fps, 131 s in total, 1.6 GB).

"Speed" is seconds of footage per second of work: 1× means a 10 s clip takes 10 s.

## Proxies (960×540 H.264, keyframe every 12 frames, AAC + 16 kHz speech WAV)

| Source | Route | Speed | Notes |
|---|---|---|---|
| 4K HEVC 10-bit | Quick Sync, all on GPU | **2.1–2.8×** | 13.7 s clip in 4.9 s |
| 8K HEVC 10-bit | Quick Sync, all on GPU | **0.74–1.16×** (about 1×) | 13 clips; short clips are slower because start-up costs about 2 s |
| 8K HEVC 10-bit, rotated | Quick Sync decode and scale, CPU turns the 540p frame | **0.51–0.56×** | 2 clips (90° and 180°) |
| 8K HEVC 10-bit | CPU only (libx264) | 0.12–0.15× | 7–8 s of work per second of footage |
| 4K HEVC 10-bit | CPU decode, libx264 or Quick Sync encode | 0.51–0.52× | The HEVC decode is the bottleneck, not the encoder |
| 4K HEVC 10-bit | D3D11VA decode, download, CPU scale | 0.87× | Copying 4K frames back to memory is costly |

Quick Sync works here **only with a DXVA2 child device** (`-init_hw_device qsv=qs:hw_any,child_device_type=dxva2`). The default D3D11 route, `scale_qsv`, and `scale_d3d11` all fail with "Could not create the texture (80070057)".

Quick Sync's own rotation (`vpp_qsv transpose`) gave wrong results on this GPU: one clip left unturned, the other turned the wrong way. So rotated clips are scaled on the GPU and turned with FFmpeg's `transpose` at 540p.

## Thumbnails (320 px wide, from the original)

| Method | 8K clip |
|---|---|
| Embedded preview frame (DJI stores a 1280×720 still) | **0.23 s** |
| Keyframe-only decode near ⅓ of the clip | 2.0–2.5 s |
| Exact-frame decode | 5.1–7.5 s |

Cutroom uses the embedded still when the clip isn't rotated, and otherwise a keyframe.

## Whole-folder import

| | Before tuning | After |
|---|---|---|
| Thumbnails for all 16 clips | about 2 min | **4 s** |
| First proxy ready | n/a | 9 s |
| All 16 clips ready | 393 s | about 145 s (estimated: 225 s measured with the two rotated clips still on the CPU; they now take 13 s each instead of 43–63 s) |
| Cache size | | 36 MB for 131 s of footage, against 1.6 GB of originals |

## What this means for 8K

The plan said to queue 8K proxies overnight if 8K ran slower than about 5× real time. **CPU-only 8K is slower than that (7–8×), but Quick Sync runs 8K at about 1×**, so no overnight queue is needed while Quick Sync works. Cutroom still prepares anything above 4K last, after every thumbnail and smaller clip. If Quick Sync fails on a file, the job tries it once more before using the CPU, and records why in the clip's `prep.note`.

## Analysis (M5)

Measured 2026-11-09 on the same laptop and footage: the 16 DJI clips (131 s), analysed from their proxies and 16 kHz speech WAVs, with Whisper `small` int8 on 4 CPU threads.

| | Time |
|---|---|
| All 16 clips (transcript, silence map, scenes, contact sheet) | **174 s** for 131 s of footage |
| Per clip | 8.4–17.7 s, about 7 s of which is fixed start-up (loading Python libraries and the Whisper model) |
| 13.7 s clip, ambient sound only | 9.3 s; VAD finds no speech, so Whisper does little |
| 7.7 s clip with 5 s of speech (Windows TTS) | 11.8 s; transcript word for word, with word timings |
| First run only | Whisper `small` downloads once (about 480 MB) to the Hugging Face cache |

Each clip runs in its own process so Whisper's memory (about 600 MB) is freed between clips. If start-up time becomes the bottleneck on long imports, batch several clips per process.

## Playback (M8)

Measured 2026-11-09 in Microsoft Edge (headless, driven by Playwright) on this laptop: six DJI proxies (4K and 8K sources, 960×540 H.264 at 29.97 fps) on the timeline, five cuts, played end to end. Every presented frame was logged with `requestVideoFrameCallback`; drift is the visible video's time against the master clock, sampled each animation frame.

| | Clips trimmed from 0.5 s | Clips from 0 s, plus a Claude trim mid-play |
|---|---|---|
| Timeline / wall clock | 62.61 s / 62.64 s | 63.61 s / 63.65 s |
| Frames shown | 30.0 per second | 29.9 per second |
| Longest wait between frames at each cut | 34, 34, 34, 67, 34 ms | 67, 50, 50, 67, 34 ms |
| Blank frames, wrong-clip frames, stalls, hard seeks | 0, 0, 0, 0 | 0, 0, 0, 0 |
| Drift, mean / max | 11 / 50 ms | 11 / 71 ms |

A frame lasts 33.4 ms, so 34 ms is a clean cut and 67 ms is one repeated frame. Before the standby started early (preroll), every cut held one or two frames (67–83 ms); before that, a bundler bug skipped the standby's seek and every cut needed a hard seek (500 ms off).

## Preview mix (M11)

Checked in Edge (headless, real dashboard, `?debug` stats sampled every 0.25 s) on a 28 s cut of three clips. The middle
clip is a test pattern with synthesized speech (Whisper found 2.74–4.16 and 4.93–6.93 s, so 10.74–14.93 s on the
timeline once the 0.77 s gap is bridged). M1: a 40 s click bed with ducking at −12 dB, volume 0.8. M2: a drone at 0.5.

| Step | M1 gain | M2 gain |
|---|---|---|
| Before speech (9–10.4 s) | 0.80 | 0.50 |
| Dipping (10.66 s) | 0.35 | 0.50 |
| Under speech (10.94–14.66 s) | 0.201 (0.8 × −12 dB) | 0.50 |
| Recovering (15.2, 15.46 s) | 0.37, 0.68 | 0.50 |
| Dragging M2's slider to 20 % (not yet sent) | 0.80 | 0.20 |
| You mute M2 | 0.80 | 0 |
| Claude sets M1 to 40 % over the API | 0.40 | 0 |
| Back in speech | 0.10 | 0 |
| You turn M1's ducking off | 0.40 | 0 |
| Ducking on, then you mute clip audio | 0.10 → 0.40 | 0 |
| Last 2 s of the video (M1 runs past the end) | 0.40 → 0.018 → 0 at 28 s | |

Every change was heard on the next sample. Playing songs stayed within 16 ms of the master clock (one 10 s
re-cue after a seek, corrected on the next frame). Drags by pointer: move snapped to the 6 s cut, a drop onto an
occupied soundtrack was refused, start and end trims and Alt + → landed as single versions.

## Export (M12)

Measured 2026-11-09 on this laptop, Quick Sync, mains power. A 25 s sequence at 3840×2160, 29.97 fps: five clips from four DJI originals (4K; 8K cropped to 60 %; 8K rotated 270° and reframed to 16:9; 8K rotated 180°) and a 1920×1080 25 fps talking clip, with two soundtracks (M1 ducked −12 dB, running past the end; M2 with a fade-out).

| | Full (3840×2160) | Half (1920×1080) |
|---|---|---|
| Time | **47.6 s** (0.53× real time) | 30.2 s (0.83×) |
| File | 120 MB, H.264 High at 38 Mbit/s + AAC 256k | 31 MB |
| Frames / length | 749 frames, 24.992 s, video and audio equal | same |

The 8K HEVC decode dominates: the half-size export is only 1.6× faster.

Checks on the full-size file:

| Check | Result |
|---|---|
| Cropped 8K clip, export frame vs the same source frame cropped on the CPU | SSIM 0.985 (0.886 for the frame three earlier, where FFmpeg's own Quick Sync seek lands) |
| Rotated 270° clip vs CPU reference | SSIM 0.973 (0.687 mirrored) |
| Ducking: ducked export minus an export with ducking off | Identical (−inf dB) everywhere except 6.5–11.5 s; speech is at 6.74–10.93 s on the timeline, so the dip starts 0.2 s early and recovers over 0.6 s, as in the preview |

## End-to-end check (M13)

Run 2026-11-09 against a separate server (`CUTROOM_PROJECTS_DIR`, port 8766), with the dashboard driven in headless Edge (Playwright) and Claude's side through the real `cutroom-mcp` tools over HTTP. Footage: one 4K and two 8K DJI clips (one rotated 270°), a 1080p clip with speech (only one 4K clip exists, so it stands in for the second), and two songs.

| Step | Result |
|---|---|
| 1–2. Import the folder from the dashboard's picker | 4 videos and 2 songs in the bin with progress; proxies and analysis done in about 2 min |
| 3. Claude builds a 45-second travel cut | `list_media` (≈300 tokens), one `get_analysis` call for all four clips, one `edit_timeline`: 5 clips, 2 soundtracks, 29.97 fps, 45.0 s, one undo step. A first attempt ran a song past its end and was refused whole with a plain sentence. The dashboard showed it live with CLAUDE badges |
| 4. By hand: reorder, trim, reframe to 9:16, mute M2, ducking on M1 | Each is a YOU entry in the activity feed (v2–v6); Undo and Redo of the ducking worked |
| 5. Claude tightens it | Trimming your c1 and switching back to 16:9 were refused ("You set … by hand"); after reading the timeline Claude trimmed only its own clips: 42.5 → 37.9 s |
| 6. Full-res still | `check_frame` on your 9:16 frame of the 8K clip: 2430×4320 px, enough for 2160×3840; matches the proxy crop (SSIM 0.97, 0.73 mirrored) |
| 7. Export from the dashboard | 2160×3840, 1136 frames, 37.905 s (= the sequence), H.264 + AAC, 53 s of work (0.71×); the music dips about 12 dB at 23–27 s, under the speech; "Export finished" is in the Windows notification history |
| 8. Test suites | Server 244 passed; dashboard svelte-check clean, vitest 58 passed |
| Sleeping laptop | Dashboard offline for 45 s while Claude edited: "Reconnecting…" at once, back and showing the edit 0.5 s after the network returned |
