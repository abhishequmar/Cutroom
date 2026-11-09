"""Analysis: pure helpers first, then real runs on synthetic footage (skipped without FFmpeg)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cutroom.app import create_app
from cutroom.commands import mark_speech
from cutroom.jobs import phase
from cutroom.library import MediaItem
from cutroom.media import analysis as an
from cutroom.media.ffmpeg import find_tools
from cutroom.media.probe import MediaInfo
from cutroom.models import Clip, Timeline

TOKEN = "analysis-test-token"
BASE = "http://127.0.0.1:8765"
H = {"X-Cutroom-Token": TOKEN}

# Silence and speech


def test_quiet_ranges_need_a_minimum_length() -> None:
    #           0.0 .. 0.5 loud, 0.5 .. 1.0 quiet, 1.0 .. 1.1 loud, 1.1 .. 1.2 quiet, then loud
    levels = [-20] * 10 + [-60] * 10 + [-20] * 2 + [-60] * 2 + [-20] * 4
    assert an.quiet_ranges(levels, 20, -40, 0.4) == [(0.5, 1.0)]
    # A quiet ending closes at the end of the audio.
    assert an.quiet_ranges([-20, -60, -60, -60], 2, -40, 1.0) == [(0.5, 2.0)]


def test_short_blips_do_not_split_a_silence() -> None:
    quiet = an.quiet_ranges([-60] * 10 + [-20] + [-60] * 10, 20, -40, 0.2)
    assert quiet == [(0.0, 0.5), (0.55, 1.05)]
    assert an.merge_ranges(quiet, an.SILENCE_BRIDGE) == [(0.0, 1.05)]


def test_silence_threshold_follows_the_noise_floor_within_limits() -> None:
    assert an.silence_threshold([-48.0] * 20 + [-15.0] * 80) == -42.0
    assert an.silence_threshold([-90.0] * 100) == -55.0  # digital silence
    assert an.silence_threshold([-20.0] * 100) == -35.0  # loud wind all the way through
    assert an.silence_threshold([]) == -50.0


def test_speech_ranges_join_close_words() -> None:
    segments = [
        {"start": 0.0, "end": 2.0, "text": "hello there friends", "words": [
            {"start": 0.2, "end": 0.5, "word": "hello"}, {"start": 0.6, "end": 0.9, "word": "there"},
            {"start": 2.0, "end": 2.4, "word": "friends"}]},
        {"start": 5.0, "end": 6.0, "text": "bye", "words": []},
    ]  # fmt: skip
    ranges = an.speech_ranges(segments)
    assert ranges == [(0.2, 0.9), (2.0, 2.4), (5.0, 6.0)]
    assert an.has_speech(segments, ranges)
    assert not an.has_speech(segments[1:], [(5.0, 5.5)])  # one word, half a second


def test_speech_in_a_clip_needs_real_overlap() -> None:
    ranges = [(2.0, 4.0)]
    assert an.speech_in(ranges, 0, 10)
    assert not an.speech_in(ranges, 3.8, 10)  # 0.2 s of a 6.2 s clip
    assert an.speech_in(ranges, 3.7, 4.2)  # 0.3 s of a 0.5 s clip
    assert not an.speech_in([], 0, 10)


def test_mark_speech_sets_flags_from_analysis_only() -> None:
    t = Timeline(project="trip", sequence=[
        Clip(id="c1", source="v1", out=5), Clip(id="c2", source="v1", **{"in": 6}, out=9),
        Clip(id="c3", source="v2", out=3, speech=True),
    ])  # fmt: skip
    changed = mark_speech(t, {"v1": [(1.0, 3.0)]})
    assert changed == ["c1"]
    assert [c.speech for c in t.sequence] == [True, False, True]  # v2 isn't analysed: left as it was


# Contact sheets


def test_contact_frames_cover_every_scene_and_favour_long_ones() -> None:
    scenes = [(0.0, 2.0), (2.0, 20.0)]
    frames = an.contact_frames(scenes, 20.0)
    assert len(frames) == 10  # one per two seconds
    by_scene = [s for _, s in frames]
    assert by_scene.count(1) == 1 and by_scene.count(2) == 9
    assert frames[0] == (1.0, 1)
    assert all(2.0 < t < 20.0 for t, s in frames if s == 2)
    assert [t for t, _ in frames] == sorted(t for t, _ in frames)


def test_contact_frames_limits() -> None:
    assert len(an.contact_frames([(0.0, 3.0)], 3.0)) == an.SHEET_MIN_FRAMES
    assert len(an.contact_frames([(0.0, 600.0)], 600.0)) == an.SHEET_MAX_FRAMES
    # More scenes than room: the longest scenes get the frames, still in time order.
    many = [(float(i), i + (5.0 if i % 10 == 0 else 1.0)) for i in range(60)]
    frames = an.contact_frames(many, 60.0)
    assert len(frames) == 24 and {1, 11, 21, 31, 41, 51} <= {s for _, s in frames}
    assert an.contact_frames([], 8.0)[0][1] == 1


def test_tiles_and_columns_follow_the_shape() -> None:
    assert an.tile_size(960, 540) == (320, 180)
    assert an.tile_size(540, 960) == (180, 320)
    assert an.tile_size(1080, 1350) == (180, 225)  # 4:5 is portrait: fits 180 wide
    assert an.sheet_columns(960, 540, 24) == 4 and an.sheet_columns(540, 960, 24) == 6
    assert an.sheet_columns(960, 540, 2) == 2
    assert an.timecode(72.34) == "1:12.3"


# Music


def test_downbeat_phase_picks_the_strongest_beat() -> None:
    strengths = [0.2, 1.0, 0.3, 0.2] * 8
    assert an.downbeat_phase(strengths) == 1
    beats = [i * 0.5 for i in range(32)]
    assert an.bars_from_beats(beats, 1) == [0.5 + 2 * i for i in range(8)]
    assert an.downbeat_phase([1.0, 2.0]) == 0  # too few beats to tell


def test_bar_energy_and_loudest_stretch() -> None:
    per_second = 10
    levels = [-30.0] * 40 + [-10.0] * 40 + [-30.0] * 20  # 10 s, loud from 4 s to 8 s
    bars = [0.0, 2.0, 4.0, 6.0, 8.0]
    energy = an.bar_energy(bars, levels, per_second, 10.0)
    assert energy == [-20, -20, 0, 0, -20]
    assert an.loudest_stretch(bars, energy, span=2) == (4.0, 8.0)


# What clients get


def test_compact_video_keeps_words_out_unless_asked() -> None:
    data = {
        "duration": 5.0, "speech": True, "language": "en",
        "transcript": [{"start": 0.123, "end": 1.987, "text": " Look at that ", "words": [
            {"start": 0.123, "end": 0.4, "word": " Look", "p": 0.9}]}],
        "speechRanges": [[0.12, 1.99]], "silences": [[2.0, 5.0]],
        "scenes": [{"start": 0.0, "end": 5.0}],
    }  # fmt: skip
    small = an.compact_video(data)
    assert small["transcript"] == [{"start": 0.1, "end": 2.0, "text": "Look at that"}]
    assert small["scenes"] == [[0.0, 5.0]]
    assert an.compact_video(data, words=True)["transcript"][0]["words"] == [[0.12, 0.4, "Look"]]
    assert an.overview("video", data) == {"speech": True, "scenes": 1, "words": 1, "opening": "Look at that"}


def test_progress_lines() -> None:
    assert an.parse_progress("@progress 0.420 Finding scene cuts\n") == (0.42, "Finding scene cuts")
    assert an.parse_progress("some warning") is None
    assert an.parse_progress("@progress x y") is None


def test_analysis_runs_after_every_proxy_except_for_songs() -> None:
    info = MediaInfo(kind="video", duration=10, width=7680, height=4320)
    clip = MediaItem(id="v1", kind="video", name="a.mp4", path="a.mp4", size=1, mtime=0, info=info)
    song = MediaItem(id="s1", kind="song", name="a.mp3", path="a.mp3", size=1, mtime=0)
    assert phase(clip, "prep") == 2 < phase(clip, "analyse") == 3
    assert phase(song, "analyse") == 1


def test_command_skips_whisper_when_transcription_is_off() -> None:
    cmd = an.command("video", Path("out"), "ffmpeg", proxy=Path("p.mp4"), speech=Path("s.wav"), duration=4, transcribe=False)
    assert "--model" not in cmd and "--speech" in cmd and cmd[1:3] == ["-m", "cutroom.media.analysis"]


# A real analysis through FFmpeg, OpenCV and librosa

TOOLS = find_tools()
needs_ffmpeg = pytest.mark.skipif(TOOLS is None, reason="FFmpeg not installed")


def _make(args: list[str]) -> None:
    import subprocess

    assert TOOLS is not None
    subprocess.run([TOOLS.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args], check=True, timeout=60)


@pytest.fixture
def footage(tmp_path: Path) -> Path:
    folder = tmp_path / "footage"
    folder.mkdir()
    # Three 2-second shots (red, test pattern, blue); a tone, 2 s of silence from 1 s to 3 s, then the tone again.
    _make([
        "-filter_complex",
        "color=c=red:s=640x360:r=25:d=2[a];testsrc2=s=640x360:r=25:d=2[b];color=c=blue:s=640x360:r=25:d=2[c];"
        "[a][b][c]concat=n=3:v=1:a=0[v];"
        "sine=f=440:d=1:r=44100[t1];anullsrc=r=44100:cl=mono,atrim=0:2[t2];sine=f=440:d=3:r=44100[t3];"
        "[t1][t2][t3]concat=n=3:v=0:a=1[s]",
        "-map", "[v]", "-map", "[s]", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(folder / "shots.mp4"),
    ])  # fmt: skip
    # 120 bpm clicks for 16 s; every fourth beat, from 0.5 s, has a bass thump (the downbeat).
    expr = (
        "0.5*sin(2*PI*1500*t)*exp(-80*mod(t,0.5))"
        "+0.9*lt(mod(t+1.5,2),0.25)*sin(2*PI*60*t)*exp(-15*mod(t+1.5,2))"
    )
    _make(["-f", "lavfi", "-i", f"aevalsrc='{expr}':s=44100:d=16", "-c:a", "libmp3lame", "-b:a", "192k", str(folder / "clicks.mp3")])
    return folder


@pytest.fixture
def live(tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(TOKEN, 8765, projects_dir=tmp_path / "projects", tools=TOOLS)
    with TestClient(app, base_url=BASE) as c:
        c.post("/api/projects", json={"name": "trip"}, headers=H)
        yield c


@needs_ffmpeg
@pytest.mark.timeout(240)
def test_analysis_finds_scenes_silence_and_beats(live: TestClient, footage: Path) -> None:
    added = live.post("/api/media/import", json={"paths": [str(footage)]}, headers=H).json()["added"]
    ids = {i["name"]: i["id"] for i in added}
    video, song = ids["shots.mp4"], ids["clicks.mp3"]

    # Put the clip on the timeline straight away; its analysis isn't ready yet.
    live.post("/api/commands", json={"by": "claude", "commands": [{"type": "add_clip", "source": video, "out": 2}]}, headers=H)

    assert live.app.state.editor.jobs.wait_idle(200)  # type: ignore[attr-defined]
    item = live.get(f"/api/media/{video}", headers=H).json()
    assert item["analysis"]["status"] == "ready", item["analysis"]
    assert set(item["files"]) >= {"analysis", "contact"}

    a = live.get(f"/api/media/{video}/analysis", headers=H).json()
    assert a["status"] == "ready" and a["duration"] == pytest.approx(6, abs=0.1)
    cuts = [s[0] for s in a["scenes"]]
    assert len(cuts) == 3 and cuts[1] == pytest.approx(2, abs=0.1) and cuts[2] == pytest.approx(4, abs=0.1)
    assert len(a["silences"]) == 1
    start, end = a["silences"][0]
    assert start == pytest.approx(1, abs=0.15) and end == pytest.approx(3, abs=0.15)
    assert a["transcript"] == [] and a["speech"] is False and "note" in a

    sheet = a["contactSheet"]
    assert Path(sheet["path"]).is_file() and sheet["path"].endswith("contact.jpg")
    assert len(sheet["frames"]) == an.SHEET_MIN_FRAMES and {s for _, s in sheet["frames"]} == {1, 2, 3}
    live.post("/api/session", headers=H)
    img = live.get(sheet["url"])
    assert img.status_code == 200 and img.content[:2] == b"\xff\xd8"

    m = live.get(f"/api/media/{song}/analysis", headers=H).json()
    assert m["tempo"] == pytest.approx(120, rel=0.04)
    bars = m["bars"]
    assert len(bars) >= 6
    assert all(b - a == pytest.approx(2.0, abs=0.1) for a, b in zip(bars, bars[1:]))
    assert (bars[0] - 0.5) % 2 == pytest.approx(0, abs=0.1) or (bars[0] - 0.5) % 2 == pytest.approx(2, abs=0.1)
    assert "beats" not in m and len(live.get(f"/api/media/{song}/analysis?beats=true", headers=H).json()["beats"]) >= 24

    rows = {r["id"]: r for r in live.get("/api/analysis", headers=H).json()["media"]}
    assert rows[video]["scenes"] == 3 and rows[song]["tempo"] == m["tempo"]


@needs_ffmpeg
def test_analysis_of_unknown_or_unready_media(live: TestClient) -> None:
    res = live.get("/api/media/v9/analysis", headers=H)
    assert res.status_code == 404 and "v9" in res.json()["error"]
