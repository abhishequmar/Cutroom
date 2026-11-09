"""Media prep: pure helpers first, then a real import through FFmpeg (skipped without it)."""

import array
import json
import subprocess
from types import SimpleNamespace
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cutroom.app import create_app
from cutroom.folders import FolderError, list_folder
from cutroom.jobs import Job, phase
from cutroom.library import Library, kind_of, scan
from cutroom.media import ffmpeg
from cutroom.media.ffmpeg import Tools, filmstrip_frames, fit, peaks_from_pcm, proxy_command, proxy_size
from cutroom.media.probe import MediaInfo, ProbeError, parse_probe

TOOLS = Tools("ffmpeg", "ffprobe")

# Trimmed ffprobe output from a DJI clip in the sample folder.
DJI = {
    "streams": [
        {"index": 0, "codec_name": "hevc", "profile": "Main 10", "codec_type": "video", "width": 3840, "height": 2160,
         "pix_fmt": "yuv420p10le", "r_frame_rate": "30000/1001", "avg_frame_rate": "30000/1001", "disposition": {"attached_pic": 0}},
        {"index": 1, "codec_name": "aac", "codec_type": "audio", "sample_rate": "48000", "channels": 2},
        {"index": 2, "codec_type": "data"},
        {"index": 5, "codec_name": "mjpeg", "codec_type": "video", "width": 1280, "height": 720, "disposition": {"attached_pic": 0}},
    ],
    "format": {"duration": "13.747067", "size": "81889417", "bit_rate": "47654916", "tags": {"creation_time": "2026-11-06T10:51:47.000000Z"}},
}  # fmt: skip


def video(**kw) -> MediaInfo:
    return MediaInfo(**{"kind": "video", "duration": 10, "width": 3840, "height": 2160, "video_codec": "hevc", **kw})


# Probing


def test_parse_dji_clip() -> None:
    info = parse_probe(DJI)
    assert info.kind == "video"
    assert (info.width, info.height, info.bit_depth) == (3840, 2160, 10)
    assert info.fps == pytest.approx(29.97, abs=0.01)
    assert info.duration == pytest.approx(13.747, abs=0.001)
    assert info.has_audio and info.channels == 2
    assert info.created.startswith("2026-11-06")
    assert info.preview_stream == 5  # DJI's embedded 1280x720 preview frame


def test_thumbnail_uses_the_embedded_preview_when_there_is_one() -> None:
    fast = ffmpeg.thumbnail_command(TOOLS, Path("in.mp4"), Path("t.jpg"), 4.0, preview_stream=5)
    assert "0:5" in fast and "-ss" not in fast
    seek = ffmpeg.thumbnail_command(TOOLS, Path("in.mp4"), Path("t.jpg"), 4.0)
    assert seek[seek.index("-skip_frame") + 1] == "nokey" and "4.000" in seek


def test_quick_sync_gets_a_second_try_before_the_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    from cutroom.jobs import encoders

    monkeypatch.delenv("CUTROOM_ENCODER", raising=False)
    assert encoders(True) == ["qsv", "qsv", "cpu"]
    assert encoders(False) == ["cpu"]
    monkeypatch.setenv("CUTROOM_ENCODER", "cpu")
    assert encoders(True) == ["cpu"]


def test_song_with_cover_art_is_a_song() -> None:
    data = {
        "streams": [
            {"codec_type": "audio", "codec_name": "mp3", "sample_rate": "44100", "channels": 2},
            {"codec_type": "video", "codec_name": "png", "disposition": {"attached_pic": 1}},
        ],
        "format": {"duration": "180.5"},
    }
    info = parse_probe(data)
    assert (info.kind, info.duration) == ("song", 180.5)


def test_phone_rotation_from_display_matrix() -> None:
    data = json.loads(json.dumps(DJI))
    data["streams"][0]["side_data_list"] = [{"rotation": -90}]
    info = parse_probe(data)
    assert info.rotation == 90
    assert info.display_size == (2160, 3840)


@pytest.mark.parametrize("data", [{"streams": [], "format": {"duration": "3"}}, {"streams": [{"codec_type": "audio"}], "format": {}}])
def test_unreadable_files_are_refused(data: dict) -> None:
    with pytest.raises(ProbeError):
        parse_probe(data)


# Sizes and commands


@pytest.mark.parametrize(
    ("size", "expected"),
    [((3840, 2160), (960, 540)), ((7680, 4320), (960, 540)), ((1080, 1920), (540, 960)), ((1440, 1080), (720, 540)), ((640, 360), (640, 360))],
)
def test_proxy_sizes_keep_the_shape(size: tuple[int, int], expected: tuple[int, int]) -> None:
    assert fit(*size, (960, 540)) == expected


def test_rotated_clip_gets_a_portrait_proxy() -> None:
    assert proxy_size(video(rotation=90)) == (540, 960)


def test_proxy_has_a_keyframe_every_12_frames() -> None:
    for encoder in ("qsv", "cpu"):
        cmd = proxy_command(TOOLS, Path("in.mp4"), Path("p.mp4"), Path("s.wav"), video(has_audio=True), encoder)
        assert cmd[cmd.index("-g") + 1] == "12"
        assert "-map" in cmd and "0:v:0" in cmd
        assert cmd[-1] == "s.wav" and "16000" in cmd
    assert "h264_qsv" in proxy_command(TOOLS, Path("i"), Path("p"), None, video(), "qsv")
    assert "libx264" in proxy_command(TOOLS, Path("i"), Path("p"), None, video(), "cpu")


def test_silent_clip_gets_no_speech_file() -> None:
    cmd = proxy_command(TOOLS, Path("in.mp4"), Path("p.mp4"), Path("s.wav"), video(has_audio=False), "cpu")
    assert "s.wav" not in cmd


def test_qsv_skips_unusual_codecs() -> None:
    assert ffmpeg.qsv_usable(video())
    assert ffmpeg.qsv_usable(video(rotation=270))
    assert not ffmpeg.qsv_usable(video(video_codec="prores"))


@pytest.mark.parametrize(("rotation", "stored", "turn"), [(270, "w=960:h=540", "transpose=cclock"), (90, "w=960:h=540", "transpose=clock"), (180, "w=960:h=540", "hflip,vflip")])
def test_rotated_clip_is_turned_upright_in_the_proxy(rotation: int, stored: str, turn: str) -> None:
    cmd = proxy_command(TOOLS, Path("in.mp4"), Path("p.mp4"), None, video(rotation=rotation), "qsv")
    vf = cmd[cmd.index("-vf") + 1]
    assert vf.startswith(f"vpp_qsv={stored}") and vf.endswith(turn)
    # The rotation flag is cleared on the input, so players don't turn it a second time.
    assert cmd[cmd.index("-display_rotation:v:0") + 1] == "0"
    assert cmd.index("-display_rotation:v:0") < cmd.index("-i")


def test_filmstrip_frame_count() -> None:
    assert filmstrip_frames(3) == 8
    assert filmstrip_frames(60) == 30
    assert filmstrip_frames(3600) == 120


def test_peaks() -> None:
    samples = array.array("h", [0] * 160 + [16384] * 160 + [-32767] * 160)
    assert peaks_from_pcm(samples.tobytes(), rate=8000, per_second=50) == [0, 127, 255]


# Queue order


def test_thumbnails_first_and_8k_last() -> None:
    small, big = SimpleNamespace(info=video()), SimpleNamespace(info=video(width=7680, height=4320))
    lib = None
    jobs = sorted(
        [
            Job((phase(big, "prep"), 0), lib, "v1", "prep"),  # type: ignore[arg-type]
            Job((phase(small, "prep"), 1), lib, "v2", "prep"),  # type: ignore[arg-type]
            Job((phase(big, "thumb"), 2), lib, "v1", "thumb"),  # type: ignore[arg-type]
        ]
    )
    assert [(j.media_id, j.task) for j in jobs] == [("v1", "thumb"), ("v2", "prep"), ("v1", "prep")]


# Library and folders


def test_kinds_and_scan(tmp_path: Path) -> None:
    for name in ("b.MP4", "a.mov", "song.mp3", "notes.txt", "clip.LRF"):
        (tmp_path / name).write_bytes(b"x")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "c.mp4").write_bytes(b"x")
    assert kind_of(Path("x.WAV")) == "song"
    assert [p.name for p in scan([tmp_path])] == ["a.mov", "b.MP4", "song.mp3"]
    assert len(scan([tmp_path], recursive=True)) == 4


def test_library_ids_and_dedupe(tmp_path: Path) -> None:
    files = [tmp_path / n for n in ("a.mp4", "b.mp4", "s.wav")]
    for f in files:
        f.write_bytes(b"x")
    lib = Library.open(tmp_path)
    added, existing = lib.add(files)
    assert [i.id for i in added] == ["v1", "v2", "s1"]
    added, existing = lib.add([files[0]])
    assert added == [] and [i.id for i in existing] == ["v1"]
    lib.update("v1", save=False, progress=0.5)
    assert Library.open(tmp_path).get("v1").progress == 0  # progress isn't saved
    assert Library.open(tmp_path).get("s1").kind == "song"


def test_list_folder(tmp_path: Path) -> None:
    (tmp_path / "Trip").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "a.mp4").write_bytes(b"12345")
    (tmp_path / "readme.txt").write_bytes(b"x")
    listing = list_folder(str(tmp_path))
    assert [d["name"] for d in listing["folders"]] == ["Trip"]
    assert listing["files"] == [{"name": "a.mp4", "path": str(tmp_path / "a.mp4"), "kind": "video", "size": 5}]
    with pytest.raises(FolderError):
        list_folder("relative/path")


# The media cookie

TOKEN = "media-test-token"
BASE = "http://127.0.0.1:8765"
H = {"X-Cutroom-Token": TOKEN}


def test_media_needs_the_cookie(tmp_path: Path) -> None:
    with TestClient(create_app(TOKEN, 8765, projects_dir=tmp_path), base_url=BASE) as c:
        c.post("/api/projects", json={"name": "trip"}, headers=H)
        cache = tmp_path / "trip" / "cache" / "v1"
        cache.mkdir(parents=True)
        (cache / "thumb.jpg").write_bytes(b"jpeg")
        assert c.get("/media/trip/v1/thumb.jpg").status_code == 401
        assert c.get("/media/trip/v1/thumb.jpg", headers=H).status_code == 401  # the header alone isn't enough
        res = c.post("/api/session", headers=H)
        assert "HttpOnly" in res.headers["set-cookie"] and "SameSite=Strict" in res.headers["set-cookie"]
        assert c.get("/media/trip/v1/thumb.jpg").content == b"jpeg"
        assert c.get("/media/trip/v1/thumb.jpg", headers={"Origin": "https://evil.example"}).status_code == 403
        assert c.get("/media/trip/v1/timeline.json").status_code == 404
        assert c.get("/media/trip/v1/..%2F..%2Ftimeline.json").status_code == 404


# A real import through FFmpeg

TOOLS_FOUND = ffmpeg.find_tools()
needs_ffmpeg = pytest.mark.skipif(TOOLS_FOUND is None, reason="FFmpeg not installed")


def _make(args: list[str]) -> None:
    assert TOOLS_FOUND is not None
    subprocess.run([TOOLS_FOUND.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args], check=True, timeout=60)


@pytest.fixture
def footage(tmp_path: Path) -> Path:
    folder = tmp_path / "footage"
    folder.mkdir()
    # A 4-second 16:9 clip with sound, a 3-second portrait clip without, a song, and a broken file.
    _make(["-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=4", "-f", "lavfi", "-i", "sine=f=440:d=4",
           "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(folder / "a_wide.mp4")])
    _make(["-f", "lavfi", "-i", "testsrc2=size=360x640:rate=25:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(folder / "b_tall.mp4")])
    _make(["-f", "lavfi", "-i", "sine=f=220:d=5", "-c:a", "libmp3lame", str(folder / "song.mp3")])
    (folder / "broken.mov").write_bytes(b"not a video")
    return folder


@pytest.fixture
def live(tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(TOKEN, 8765, projects_dir=tmp_path / "projects", tools=TOOLS_FOUND)
    with TestClient(app, base_url=BASE) as c:
        c.post("/api/projects", json={"name": "trip"}, headers=H)
        yield c


@needs_ffmpeg
def test_import_makes_playable_proxies(live: TestClient, footage: Path, tmp_path: Path) -> None:
    res = live.post("/api/media/import", json={"paths": [str(footage)]}, headers=H)
    assert res.status_code == 200, res.text
    body = res.json()
    by_name = {i["name"]: i for i in body["added"]}
    assert set(by_name) == {"a_wide.mp4", "b_tall.mp4", "song.mp3", "broken.mov"}
    assert by_name["broken.mov"]["status"] == "failed"
    assert by_name["a_wide.mp4"]["info"]["duration"] == pytest.approx(4, abs=0.1)

    assert live.app.state.editor.jobs.wait_idle(120)  # type: ignore[attr-defined]
    media = {i["name"]: i for i in live.get("/api/media", headers=H).json()["media"]}
    wide, tall, song = media["a_wide.mp4"], media["b_tall.mp4"], media["song.mp3"]
    assert wide["status"] == "ready", wide
    analysis = {"analysis", "contact"}
    assert set(wide["files"]) == {"proxy", "thumb", "filmstrip", "peaks", "speech"} | analysis
    assert set(tall["files"]) == {"proxy", "thumb", "filmstrip"} | analysis  # silent: no speech, no waveform
    assert set(song["files"]) == {"audio", "peaks", "analysis"}
    assert wide["prep"]["encoder"] in ("qsv", "cpu")
    assert wide["filmstripFrames"] == 8

    cache = tmp_path / "projects" / "trip" / "cache"
    proxy = cache / wide["id"] / "proxy.mp4"
    out = json.loads(subprocess.run(
        [TOOLS_FOUND.ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,codec_name",
         "-of", "json", str(proxy)], capture_output=True, text=True, check=True).stdout)  # type: ignore[union-attr]
    assert out["streams"][0] == {"codec_name": "h264", "width": 960, "height": 540}
    keys = subprocess.run(
        [TOOLS_FOUND.ffprobe, "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey", "-show_entries",
         "frame=pts_time", "-of", "csv=p=0", str(proxy)], capture_output=True, text=True, check=True).stdout.split()  # type: ignore[union-attr]
    assert len(keys) == 10  # 120 frames, one keyframe every 12
    assert float(keys[1]) == pytest.approx(0.4)

    tall_proxy = json.loads(subprocess.run(
        [TOOLS_FOUND.ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json",
         str(cache / tall["id"] / "proxy.mp4")], capture_output=True, text=True, check=True).stdout)  # type: ignore[union-attr]
    assert tall_proxy["streams"][0] == {"width": 360, "height": 640}

    peaks = json.loads((cache / song["id"] / "peaks.json").read_text())
    assert peaks["perSecond"] == 50 and len(peaks["peaks"]) == pytest.approx(250, abs=3)

    # The browser can load and seek the proxy once it has the media cookie.
    live.post("/api/session", headers=H)
    res = live.get(wide["files"]["proxy"], headers={"Range": "bytes=0-99"})
    assert res.status_code == 206 and len(res.content) == 100

    # The proxy's source can go on the timeline, using its real length.
    res = live.post("/api/commands", json={"by": "claude", "commands": [{"type": "add_clip", "source": wide["id"]}]}, headers=H)
    assert res.json()["entry"]["label"] == f"Added a_wide (c1) at the end"
    assert live.get(f"/api/media/{wide['id']}", headers=H).json()["used"] == ["c1"]


@needs_ffmpeg
def test_importing_again_adds_nothing(live: TestClient, footage: Path) -> None:
    live.post("/api/media/import", json={"paths": [str(footage / "song.mp3")]}, headers=H)
    res = live.post("/api/media/import", json={"paths": [str(footage / "song.mp3")]}, headers=H).json()
    assert res["added"] == [] and res["alreadyInBin"] == ["s1"]
    live.app.state.editor.jobs.wait_idle(60)  # type: ignore[attr-defined]


@needs_ffmpeg
def test_unfinished_prep_resumes_after_restart(tmp_path: Path, footage: Path) -> None:
    projects = tmp_path / "projects"
    with TestClient(create_app(TOKEN, 8765, projects_dir=projects, tools=TOOLS_FOUND), base_url=BASE) as c:
        c.post("/api/projects", json={"name": "trip"}, headers=H)
        c.post("/api/media/import", json={"paths": [str(footage / "song.mp3")]}, headers=H)
        assert c.app.state.editor.jobs.wait_idle(60)  # type: ignore[attr-defined]
    # Lose a prepared file, as if the server stopped partway.
    (projects / "trip" / "cache" / "s1" / "peaks.json").unlink()

    app = create_app(TOKEN, 8765, projects_dir=projects, tools=TOOLS_FOUND)
    app.state.editor.open_latest()
    with TestClient(app, base_url=BASE) as c:
        assert app.state.editor.jobs.wait_idle(60)
        assert c.get("/api/media/s1", headers=H).json()["status"] == "ready"
    assert (projects / "trip" / "cache" / "s1" / "peaks.json").is_file()
