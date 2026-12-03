"""M12 export: the FFmpeg commands and mix maths (pure), and a real export through FFmpeg."""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cutroom import notify
from cutroom.app import create_app
from cutroom.media import export, ffmpeg
from cutroom.media.export import Source, Span
from cutroom.media.probe import MediaInfo
from cutroom.models import Crop, Duck, Format, MusicItem, Soundtrack, Timeline, TrackMix
from cutroom.renders import FrameCounter, RenderBook, export_name

TOKEN = "test-token-123"
BASE = "http://127.0.0.1:8765"
H = {"X-Cutroom-Token": TOKEN}
TOOLS = ffmpeg.Tools("ffmpeg", "ffprobe")


def timeline(clips: list[tuple[str, float, float]], fps: float = 25, **audio: object) -> Timeline:
    return Timeline.model_validate({
        "project": "trip",
        "format": {"aspect": "16:9", "width": 3840, "height": 2160, "fps": fps},
        "sequence": [{"id": f"c{i + 1}", "source": s, "in": a, "out": b} for i, (s, a, b) in enumerate(clips)],
        "audio": audio or {},
    })  # fmt: skip


# Sizes and timing


def test_ntsc_rates_are_exact_fractions() -> None:
    assert export.frame_rate(29.97) == Fraction(30000, 1001)
    assert export.frame_rate(30000 / 1001) == Fraction(30000, 1001)
    assert export.frame_rate(23.976) == Fraction(24000, 1001)
    assert export.frame_rate(25) == 25
    assert export.rate_text(Fraction(30000, 1001)) == "30000/1001"


def test_presets() -> None:
    fmt = Format(aspect="4:5", width=2160, height=2700)
    assert export.output_size(fmt) == (2160, 2700)
    assert export.output_size(fmt, "half") == (1080, 1350)


def test_clip_boundaries_land_on_whole_frames_and_add_up() -> None:
    t = timeline([("v1", 0, 1.01), ("v2", 3, 5.02), ("v1", 2, 2.5)])
    spans = export.frame_spans(t, Fraction(25))
    assert spans == [Span("c1", 0, 25), Span("c2", 25, 51), Span("c3", 76, 12)]
    assert sum(s.frames for s in spans) == round(t.duration * 25)


# Crops


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_stored_crop_covers_the_same_pixels(rotation: int) -> None:
    """Map a point inside the upright crop to the stored frame and check it is inside the stored crop."""
    crop = Crop(x=0.1, y=0.2, w=0.5, h=0.4)
    s = export.stored_crop(crop, rotation)
    for fx, fy in [(0.15, 0.25), (0.55, 0.55), (0.3, 0.5)]:
        # Upright (X, Y) → stored (u, v) as fractions, for a picture shown turned `rotation`° clockwise.
        u, v = {0: (fx, fy), 90: (fy, 1 - fx), 180: (1 - fx, 1 - fy), 270: (1 - fy, fx)}[rotation]
        assert s.x <= u <= s.x + s.w and s.y <= v <= s.y + s.h
    assert s.w * s.h == pytest.approx(crop.w * crop.h)


def test_crop_pixels_are_even_and_inside() -> None:
    w, h, x, y = export.crop_pixels((7680, 4320), Crop(x=0.333, y=0.5, w=0.667, h=0.5))
    assert (w % 2, h % 2, x % 2, y % 2) == (0, 0, 0, 0)
    assert x + w <= 7680 and y + h <= 4320


def test_matching_shape_fills_and_other_shapes_get_bars() -> None:
    assert export.fit_inside((4608, 2592), (3840, 2160)) == (3840, 2160)
    assert export.fit_inside((4610, 2590), (3840, 2160)) == (3840, 2160)  # within 2 %
    assert export.fit_inside((1080, 1920), (3840, 2160)) == (1216, 2160)  # portrait in 16:9: pillarbox


def _source(rotation: int = 0, codec: str = "hevc", audio: bool = True) -> Source:
    info = MediaInfo(kind="video", duration=14, width=7680, height=4320, fps=29.97, video_codec=codec,
                     rotation=rotation, has_audio=audio)  # fmt: skip
    return Source(Path("E:/clips/a.mp4"), info)


def test_quick_sync_keeps_frames_on_the_gpu_when_it_can() -> None:
    crop = Crop(x=0.2, y=0.2, w=0.6, h=0.6)
    vf = export.video_filter(_source(), crop, (3840, 2160), Fraction(30000, 1001), 2.5, "qsv")
    assert vf.startswith("trim=start=2.500000,setpts=PTS-STARTPTS,fps=30000/1001,vpp_qsv=")
    assert "cx=1536:cy=864:cw=4608:ch=2592:w=3840:h=2160" in vf
    assert "hwdownload" not in vf and "pad" not in vf
    assert "colorspace=bt709" in vf


def test_quick_sync_on_a_rotated_clip_crops_sideways_then_turns() -> None:
    vf = export.video_filter(_source(rotation=270), Crop(), (2160, 3840), Fraction(25), 0, "qsv")
    assert "w=3840:h=2160" in vf  # scaled in stored orientation
    assert vf.endswith("hwdownload,format=nv12,transpose=cclock")


def test_a_crop_of_another_shape_gets_bars_not_stretched() -> None:
    vf = export.video_filter(_source(), Crop(), (2160, 3840), Fraction(25), 0, "cpu")
    assert "crop=7680:4320:0:0,scale=2160:1216:flags=lanczos,pad=2160:3840:(ow-iw)/2:(oh-ih)/2:color=black" in vf
    qsv = export.video_filter(_source(), Crop(), (2160, 3840), Fraction(25), 0, "qsv")
    assert "w=2160:h=1216" in qsv and qsv.endswith("hwdownload,format=nv12,pad=2160:3840:(ow-iw)/2:(oh-ih)/2:color=black")


def test_slow_motion_retimes_before_the_frame_rate_and_drops_the_sound(tmp_path: Path) -> None:
    vf = export.video_filter(_source(), Crop(), (3840, 2160), Fraction(25), 1.0, "qsv", 0.25)
    assert vf.startswith("trim=start=1.000000,setpts=(PTS-STARTPTS)/0.25,fps=25,")
    # 2 s on the timeline at 0.25× reads 0.5 s of the source (plus the margin), with silence for sound.
    cmd = " ".join(export.segment_command(
        TOOLS, _source(), 1.0, Crop(), 50, Fraction(25), (3840, 2160), "qsv", tmp_path / "s.mp4", tmp_path / "s.wav", 0.25
    ))  # fmt: skip
    assert "-ss 1.000000 -t 1.500 " in cmd
    assert "anullsrc" in cmd and "[0:a:0]" not in cmd and "atrim=end_sample=96000" in cmd


def test_slowed_clips_lengthen_the_timeline_and_carry_no_speech() -> None:
    t = timeline([("v1", 0, 1), ("v2", 0, 2), ("v3", 0, 1)])
    t.sequence[1].speed = 0.5
    assert [(s.first, s.frames) for s in export.frame_spans(t, Fraction(25))] == [(0, 25), (25, 100), (125, 25)]
    speech = export.speech_on_timeline(t, lambda src: [(0.0, 1.0)], bridge=0)
    assert speech == [(0.0, 1.0), (5.0, 6.0)]


def test_segment_seeks_with_file_timestamps_and_writes_exact_lengths(tmp_path: Path) -> None:
    cmd = export.segment_command(
        TOOLS, _source(), 2.5, Crop(), 75, Fraction(25), (3840, 2160), "qsv", tmp_path / "s.mp4", tmp_path / "s.wav"
    )
    text = " ".join(cmd)
    assert "-ss 2.500000 -t 4.000 -copyts -start_at_zero -i" in text
    assert "-frames:v 75" in text and "h264_qsv" in text and "-bf 0" in text
    assert "atrim=start=2.500000" in text and "atrim=end_sample=144000" in text  # 3 s at 48 kHz
    silent = export.segment_command(
        TOOLS, _source(audio=False, codec="prores"), 0, Crop(), 50, Fraction(25), (1920, 1080), "cpu",
        tmp_path / "s.mp4", tmp_path / "s.wav",
    )  # fmt: skip
    assert "anullsrc=r=48000:cl=stereo" in " ".join(silent) and "libx264" in silent


def test_concat_list_quotes_paths(tmp_path: Path) -> None:
    text = export.concat_list([tmp_path / "it's.wav", tmp_path / "b.wav"], [1.5, None])
    assert "it'\\''s.wav'" in text
    assert text.count("outpoint") == 1 and "outpoint 1.500000" in text


# The mix: the export must follow the preview's rules (web/src/lib/mix.ts)


def _ev(expr: str, t: float) -> float:
    """Evaluate an FFmpeg volume expression in Python (same function names and syntax)."""
    clip = lambda x, lo, hi: min(max(x, lo), hi)  # noqa: E731
    return float(eval(expr, {"__builtins__": {}}, {"clip": clip, "min": min, "max": max, "pow": pow, "t": t}))


def _duck_depth(ranges: list[tuple[float, float]], t: float, attack: float = 0.2, release: float = 0.6) -> float:
    """mix.ts duckDepth, line for line."""
    d = 0.0
    for s, e in ranges:
        if t < s - attack:
            break
        if t > e + release:
            continue
        if t < s:
            d = max(d, (t - (s - attack)) / attack)
        elif t <= e:
            return 1
        else:
            d = max(d, 1 - (t - e) / release)
    return min(1, max(0, d))


def _fade_gain(item: MusicItem, t: float, video_end: float) -> float:
    """mix.ts fadeGain, line for line."""
    length = item.out - item.in_
    local = t - item.start
    if local < 0 or local > length:
        return 0
    g = 1.0
    if item.fade_in > 0 and local < item.fade_in:
        g *= local / item.fade_in
    if item.fade_out > 0 and local > length - item.fade_out:
        g *= (length - local) / item.fade_out
    if video_end > 0 and item.end > video_end + 1e-3:
        if t >= video_end:
            return 0
        fade = min(2, video_end)
        if t > video_end - fade:
            g *= (video_end - t) / fade
    return min(1, max(0, g))


def test_speech_on_the_timeline_matches_the_preview() -> None:
    t = timeline([("v1", 10, 20), ("v2", 16, 30)])
    ranges = export.speech_on_timeline(t, lambda src: [(18, 22), (26, 40)] if src == "v2" else None, bridge=0)
    assert ranges == [(12, 16), (20, 24)]
    t.sequence[0].speech = True
    assert export.speech_on_timeline(t, lambda src: None) == [(0, 10)]  # only c1 is flagged
    assert export.speech_on_timeline(timeline([("v1", 0, 10)]), lambda s: [(1, 2), (2.5, 3), (6, 7)]) == [(1, 3), (6, 7)]


def test_song_level_follows_fades_volume_ducking_and_the_end_of_the_video() -> None:
    track = Soundtrack(id="m1", volume=0.7, duck=Duck(on=True, amount_db=-12))
    item = MusicItem(id="i1", source="s1", start=1, in_=5, out=16, fade_in=2, fade_out=1.5)  # ends at 12
    speech = [(3.0, 4.5), (6.0, 6.4), (30, 31)]
    video_end = 10.0  # the song runs past the end of the video
    expr = export.item_gain_expr(track, item, video_end, speech, clip_on=True)
    assert "30" not in expr  # speech far outside the song is left out
    for i in range(0, 1300):
        t = i / 100
        want = _fade_gain(item, t, video_end) * track.volume * 10 ** (-12 * _duck_depth(speech, t) / 20)
        inside = item.start <= t <= min(item.end, video_end)
        if inside:  # outside, adelay supplies silence and the mix ends with the video
            assert _ev(expr, t) == pytest.approx(want, abs=1e-6), t


def test_no_ducking_while_clip_audio_is_off() -> None:
    track = Soundtrack(id="m1", duck=Duck(on=True))
    item = MusicItem(id="i1", source="s1", start=0, out=10)
    assert "pow" not in export.item_gain_expr(track, item, 10, [(2, 3)], clip_on=False)
    assert export.clip_audible(TrackMix(volume=0.5)) and not export.clip_audible(TrackMix(mute=True))
    assert not export.clip_audible(TrackMix(volume=0))


def test_mix_leaves_out_muted_tracks_and_songs_after_the_end(tmp_path: Path) -> None:
    t = timeline(
        [("v1", 0, 10)],
        clipAudio={"volume": 0.5, "mute": False},
        soundtracks=[
            {"id": "m1", "volume": 0.8, "items": [{"id": "i1", "source": "s1", "start": 0, "out": 5},
                                                   {"id": "i2", "source": "s1", "start": 10, "out": 5}]},
            {"id": "m2", "mute": True, "items": [{"id": "i3", "source": "s2", "start": 0, "out": 5}]},
            {"id": "m3", "items": [{"id": "i4", "source": "s2", "start": 2.5, "in": 1, "out": 4}]},
        ],
    )  # fmt: skip
    paths = {"s1": tmp_path / "a.mp3", "s2": tmp_path / "b.mp3"}
    songs = export.audible_songs(t, 10, paths)
    assert [s.item.id for s in songs] == ["i1", "i4"]
    graph = export.mix_graph(t, songs, 10, [])
    assert "[1:a]aformat=sample_fmts=fltp:channel_layouts=stereo,volume=0.5[a0]" in graph
    assert "adelay=delays=120000S:all=1" in graph  # i4 starts 2.5 s in
    assert "amix=inputs=3:normalize=0:duration=first" in graph
    assert "alimiter" in graph and "latency=1" in graph
    cmd = export.final_command(TOOLS, tmp_path / "v.txt", tmp_path / "a.txt", tmp_path / "g.txt", songs, 10, tmp_path / "o.mp4")
    text = " ".join(cmd)
    assert "-ss 1.000000 -t 3.000000 -i" in text and "-c:v copy" in text and "-t 10.000000" in text


def test_negative_numbers_read_correctly_in_expressions() -> None:
    expr = export.duck_depth_expr([(0.1, 0.5)])
    assert expr is not None and "t-(-0.1)" in expr
    assert _ev(expr, 0.0) == pytest.approx(0.5)


# Bookkeeping


def test_render_book_numbers_and_saves(tmp_path: Path) -> None:
    book = RenderBook(tmp_path)
    fields = dict(version=3, by="you", width=3840, height=2160, fps=25, duration=10, clips=2, songs=0)
    a, b = book.add(**fields), book.add(**fields)
    assert (a.id, b.id) == ("r1", "r2")
    book.update("r1", status="done", progress=1.0)
    again = RenderBook(tmp_path)
    assert [r.id for r in again.all()] == ["r2", "r1"]
    assert [r.id for r in again.unfinished()] == ["r2"]


def test_export_names_never_overwrite(tmp_path: Path) -> None:
    assert export_name("trip", 4, (3840, 2160), tmp_path) == "trip-v4-3840x2160.mp4"
    (tmp_path / "trip-v4-3840x2160.mp4").write_bytes(b"")
    assert export_name("trip", 4, (3840, 2160), tmp_path) == "trip-v4-3840x2160-2.mp4"


def test_frame_counter_reads_progress_lines() -> None:
    seen: list[float] = []
    counter = FrameCounter(50, seen.append)
    for line in ["frame=10\n", "fps=20\n", "frame=50\n"]:
        counter.line(line)
    assert counter.frames == 50 and seen == [0.2, 1.0]


def test_toast_xml_escapes_text_and_opens_the_file(tmp_path: Path) -> None:
    xml = notify.toast_xml("Export finished", "a <b> & c", str(tmp_path / "out.mp4"))
    assert "a &lt;b&gt; &amp; c" in xml and 'launch="file:///' in xml
    assert not notify.enabled()  # tests turn notifications off


# A real export through FFmpeg

TOOLS_FOUND = ffmpeg.find_tools()
needs_ffmpeg = pytest.mark.skipif(TOOLS_FOUND is None, reason="FFmpeg not installed")


def _make(args: list[str]) -> None:
    assert TOOLS_FOUND is not None
    subprocess.run([TOOLS_FOUND.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args], check=True, timeout=60)


def _probe(path: Path) -> dict:
    assert TOOLS_FOUND is not None
    out = subprocess.run(
        [TOOLS_FOUND.ffprobe, "-v", "error", "-count_frames", "-show_entries",
         "stream=codec_type,codec_name,width,height,nb_read_frames,r_frame_rate:format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    return json.loads(out)


def _luma(path: Path, frame: int, area: str) -> int:
    """Average brightness of ``area`` (w:h:x:y) in one frame."""
    assert TOOLS_FOUND is not None
    out = subprocess.run(
        [TOOLS_FOUND.ffmpeg, "-v", "error", "-i", str(path), "-vf",
         f"select=eq(n\\,{frame}),crop={area},scale=1:1:flags=area,format=gray", "-frames:v", "1", "-f", "rawvideo", "-"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip
    return out[0]


def _loudness(path: Path, hz: int) -> list[float]:
    """RMS level in dB of each half second of the sound, around ``hz`` only (each test sound has its own pitch)."""
    assert TOOLS_FOUND is not None
    band = f"bandpass=f={hz}:width_type=q:w=8,bandpass=f={hz}:width_type=q:w=8"
    err = subprocess.run(
        [TOOLS_FOUND.ffmpeg, "-hide_banner", "-i", str(path), "-af",
         f"{band},asetnsamples=24000,astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level",
         "-f", "null", "-"],
        capture_output=True, text=True,
    ).stderr  # fmt: skip
    return [float(line.split("=")[1]) for line in err.splitlines() if "RMS_level=" in line]


@pytest.fixture
def footage(tmp_path: Path) -> Path:
    folder = tmp_path / "footage"
    folder.mkdir()
    _make(["-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=4", "-f", "lavfi", "-i", "sine=f=440:d=4",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(folder / "a_wide.mp4")])
    _make(["-f", "lavfi", "-i", "testsrc2=size=360x640:rate=25:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
           str(folder / "b_tall.mp4")])
    _make(["-f", "lavfi", "-i", "sine=f=220:d=12", "-c:a", "libmp3lame", str(folder / "song.mp3")])
    _make(["-f", "lavfi", "-i", "sine=f=660:d=6", "-c:a", "libmp3lame", str(folder / "bed.mp3")])
    return folder


@pytest.fixture
def live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("CUTROOM_ANALYSIS", "off")
    app = create_app(TOKEN, 8765, projects_dir=tmp_path / "projects", tools=TOOLS_FOUND)
    with TestClient(app, base_url=BASE) as c:
        c.post("/api/projects", json={"name": "trip"}, headers=H)
        yield c


def _wait(c: TestClient, render_id: str, timeout: float = 180) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        r = next(r for r in c.get("/api/renders", headers=H).json()["renders"] if r["id"] == render_id)
        if r["status"] not in ("queued", "working"):
            return r
        time.sleep(0.2)
    raise AssertionError(f"{render_id} didn't finish")


@needs_ffmpeg
def test_export_with_two_soundtracks(live: TestClient, footage: Path) -> None:
    added = live.post("/api/media/import", json={"paths": [str(footage)]}, headers=H).json()["added"]
    ids = {i["name"]: i["id"] for i in added}
    assert live.app.state.editor.jobs.wait_idle(120)  # type: ignore[attr-defined]
    v, tall = ids["a_wide.mp4"], ids["b_tall.mp4"]
    cmds = [
        {"type": "set_format", "aspect": "16:9", "width": 1280, "height": 720, "fps": 30},
        {"type": "add_clip", "source": v, "in": 0.5, "out": 2.5},
        {"type": "add_clip", "source": tall, "in": 0, "out": 2},
        {"type": "add_clip", "source": v, "in": 3, "out": 4},
        {"type": "add_soundtrack"},
        {"type": "add_soundtrack"},
        {"type": "place_music", "source": ids["song.mp3"], "track": "m1", "start": 0, "in": 1, "out": 9, "fadeIn": 1},
        {"type": "place_music", "source": ids["bed.mp3"], "track": "m2", "start": 2, "out": 2},
        {"type": "set_mix", "track": "m2", "volume": 0.5},
    ]
    res = live.post("/api/commands", json={"by": "you", "commands": cmds}, headers=H)
    assert res.status_code == 200, res.text
    # The tall clip uses its whole frame, so it is pillarboxed rather than stretched.
    live.post("/api/commands", json={"by": "you", "commands": [{"type": "set_crop", "clip": "c2", "x": 0, "y": 0, "w": 1, "h": 1}]}, headers=H)

    queued = live.post("/api/renders", json={"by": "you"}, headers=H)
    assert queued.status_code == 202, queued.text
    assert queued.json()["duration"] == 5 and queued.json()["songs"] == 2
    done = _wait(live, queued.json()["id"])
    assert done["status"] == "done", done
    out = Path(done["path"])
    assert out.name == "trip-v2-1280x720.mp4" and out.is_file()
    assert not (out.parent / ".work" / done["id"]).exists()

    info = _probe(out)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    audio = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert (video["codec_name"], video["width"], video["height"], video["r_frame_rate"]) == ("h264", 1280, 720, "30/1")
    assert int(video["nb_read_frames"]) == 150
    assert audio["codec_name"] == "aac"
    assert float(info["format"]["duration"]) == pytest.approx(5.0, abs=0.03)

    # Pillarbox on the tall clip (frames 60–119): black at the sides, picture in the middle.
    assert _luma(out, 90, "200:720:0:0") < 25 and _luma(out, 90, "200:720:1080:0") < 25
    assert _luma(out, 90, "200:720:540:0") > 60

    # Sound, half a second at a time. Clip audio (440 Hz) plays under the wide clip
    # (0–2 s and 4–5 s) and stops for the silent tall clip. (The window starting on a
    # cut is skipped: the band filter rings for a few ms.)
    tone = _loudness(out, 440)
    assert len(tone) == 10
    assert min(tone[0], tone[3], tone[8]) > max(tone[5], tone[7]) + 30
    # The song (220 Hz) fades in over 1 s, and fades out over the last 2 s because it
    # runs past the end of the video.
    song = _loudness(out, 220)
    assert song[0] < song[1] - 4
    assert song[9] < song[5] - 10 < song[3] - 10
    # The bed (660 Hz, M2) starts at 2 s and lasts 2 s.
    bed = _loudness(out, 660)
    assert min(bed[4:8]) > max(bed[0:3] + bed[9:]) + 20


@needs_ffmpeg
def test_export_refusals_and_cancel(live: TestClient, footage: Path) -> None:
    res = live.post("/api/renders", json={"by": "you"}, headers=H)
    assert res.status_code == 422 and "no clips" in res.json()["error"]
    assert live.post("/api/renders", json={"by": "you", "preset": "8k"}, headers=H).status_code == 422

    added = live.post("/api/media/import", json={"paths": [str(footage / "a_wide.mp4")]}, headers=H).json()["added"]
    live.post("/api/commands", json={"by": "you", "commands": [{"type": "add_clip", "source": added[0]["id"]}]}, headers=H)
    # Queued behind media prep, so it is still waiting when cancelled.
    queued = live.post("/api/renders", json={"by": "claude", "preset": "half"}, headers=H).json()
    cancelled = live.post(f"/api/renders/{queued['id']}/cancel", json={"by": "you"}, headers=H)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert live.post(f"/api/renders/{queued['id']}/cancel", json={"by": "you"}, headers=H).status_code == 422
    assert live.app.state.editor.jobs.wait_idle(120)  # type: ignore[attr-defined]
    assert _wait(live, queued["id"])["status"] == "cancelled"
    assert live.get("/api/state", headers=H).json()["renders"][0]["id"] == queued["id"]
    assert live.post("/api/renders/r9/cancel", json={"by": "you"}, headers=H).status_code == 404
