import pytest
from pydantic import ValidationError

from cutroom.commands import CommandError, parse, run, run_all, summarise
from cutroom.models import Clip, Crop, MusicItem, Soundtrack, Timeline


def timeline() -> Timeline:
    return Timeline.model_validate(
        {
            "project": "trip",
            "sequence": [
                {"id": "c1", "source": "A.mp4", "in": 0, "out": 5},
                {"id": "c2", "source": "B.mp4", "in": 2, "out": 8},
                {"id": "c3", "source": "C.mp4", "in": 0, "out": 4, "setBy": "you"},
            ],
            "audio": {
                "soundtracks": [
                    {
                        "id": "m1",
                        "items": [
                            {"id": "i1", "source": "music/low-tide.wav", "start": 0, "out": 10},
                            {"id": "i2", "source": "music/rope.wav", "start": 20, "out": 10, "setBy": "you"},
                        ],
                    }
                ]
            },
        }
    )


def do(t: Timeline, data: dict, by: str = "claude") -> str:
    return run(t, parse(data), by)  # type: ignore[arg-type]


def order(t: Timeline) -> list[str]:
    return [c.id for c in t.sequence]


# Parsing


def test_unknown_command_is_refused() -> None:
    with pytest.raises(ValidationError):
        parse({"type": "explode"})


def test_unknown_fields_are_refused() -> None:
    with pytest.raises(ValidationError):
        parse({"type": "remove_clip", "clip": "c1", "position": 3})


def test_camel_case_fields() -> None:
    cmd = parse({"type": "set_ducking", "track": "m1", "amountDb": -6})
    assert cmd.amount_db == -6  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "data",
    [
        {"type": "move_clip", "clip": "c1"},
        {"type": "move_clip", "clip": "c1", "after": "c2", "before": "c3"},
        {"type": "trim_clip", "clip": "c1"},
        {"type": "set_mix", "track": "m1"},
        {"type": "move_music", "item": "i1"},
        {"type": "remove_clip", "clip": "../c1"},
    ],
)
def test_incomplete_commands_are_refused(data: dict) -> None:
    with pytest.raises(ValidationError):
        parse(data)


# Video


def test_add_clip_appends_with_a_new_id() -> None:
    t = timeline()
    label = do(t, {"type": "add_clip", "source": "D.mp4", "in": 1, "out": 3})
    assert order(t) == ["c1", "c2", "c3", "c4"]
    assert t.clip("c4").set_by == "claude"
    assert label == "Added D (c4) at the end"


def test_add_clip_after_and_before() -> None:
    t = timeline()
    do(t, {"type": "add_clip", "source": "D.mp4", "out": 3, "after": "c1"})
    do(t, {"type": "add_clip", "source": "E.mp4", "out": 3, "before": "c1"})
    assert order(t) == ["c5", "c1", "c4", "c2", "c3"]


def test_add_clip_after_a_missing_clip() -> None:
    with pytest.raises(CommandError, match="no clip 'c9'"):
        do(timeline(), {"type": "add_clip", "source": "D.mp4", "out": 3, "after": "c9"})


def test_move_clip_by_id() -> None:
    t = timeline()
    assert do(t, {"type": "move_clip", "clip": "c1", "after": "c2"}) == "Moved A (c1) after c2"
    assert order(t) == ["c2", "c1", "c3"]
    do(t, {"type": "move_clip", "clip": "c1", "before": "c2"})
    assert order(t) == ["c1", "c2", "c3"]


def test_move_clip_after_itself() -> None:
    with pytest.raises(CommandError, match="itself"):
        do(timeline(), {"type": "move_clip", "clip": "c1", "after": "c1"})


def test_trim_clip() -> None:
    t = timeline()
    label = do(t, {"type": "trim_clip", "clip": "c2", "in": 3.5})
    assert (t.clip("c2").in_, t.clip("c2").out) == (3.5, 8)
    assert label == "Trimmed B (c2) to 3.5s–8s of the source"


def test_trim_clip_backwards_is_refused() -> None:
    with pytest.raises(CommandError, match="before it starts"):
        do(timeline(), {"type": "trim_clip", "clip": "c2", "out": 1})


def test_set_speed_stretches_the_clip_on_the_timeline() -> None:
    t = timeline()
    label = do(t, {"type": "set_speed", "clip": "c2", "speed": 0.5})
    c2 = t.clip("c2")
    assert (c2.in_, c2.out, c2.speed, c2.duration) == (2, 8, 0.5, 12)
    assert label == "Set B (c2) to 0.5× slow motion, now 12s long"
    assert t.clip_starts()["c3"] == 17 and t.duration == 21
    # Trimming keeps the speed; in/out stay source seconds.
    do(t, {"type": "trim_clip", "clip": "c2", "out": 6})
    assert (t.clip("c2").speed, t.clip("c2").duration) == (0.5, 8)
    assert do(t, {"type": "set_speed", "clip": "c2", "speed": 1}) == "Set B (c2) back to normal speed (4s)"


def test_set_speed_limits_and_your_clips() -> None:
    with pytest.raises(ValidationError):
        parse({"type": "set_speed", "clip": "c1", "speed": 0.05})
    with pytest.raises(CommandError, match="by hand"):
        run(timeline(), parse({"type": "set_speed", "clip": "c3", "speed": 0.5}), "claude")


def test_set_crop() -> None:
    t = timeline()
    label = do(t, {"type": "set_crop", "clip": "c1", "x": 0.2, "y": 0.1, "w": 0.5, "h": 0.5})
    assert t.clip("c1").crop == Crop(x=0.2, y=0.1, w=0.5, h=0.5)
    assert "Reframed A (c1)" in label


def test_crop_outside_the_frame_is_refused() -> None:
    with pytest.raises(CommandError, match="right edge"):
        do(timeline(), {"type": "set_crop", "clip": "c1", "x": 0.6, "y": 0, "w": 0.5, "h": 1})


def test_remove_clip() -> None:
    t = timeline()
    do(t, {"type": "remove_clip", "clip": "c2"})
    assert order(t) == ["c1", "c3"]


def test_set_format_keeps_fps() -> None:
    t = timeline()
    label = do(t, {"type": "set_format", "aspect": "9:16", "width": 1080, "height": 1920})
    assert (t.format.aspect, t.format.width, t.format.fps) == ("9:16", 1080, 25)
    assert label == "Set the format to 9:16, 1080×1920 at 25 fps"


# Your edits stick


@pytest.mark.parametrize(
    "data",
    [
        {"type": "move_clip", "clip": "c3", "before": "c1"},
        {"type": "trim_clip", "clip": "c3", "out": 2},
        {"type": "set_crop", "clip": "c3", "x": 0, "y": 0, "w": 0.5, "h": 0.5},
        {"type": "remove_clip", "clip": "c3"},
        {"type": "move_music", "item": "i2", "start": 40},
        {"type": "remove_music", "item": "i2"},
        {"type": "remove_soundtrack", "track": "m1"},
    ],
)
def test_claude_leaves_your_edits_alone(data: dict) -> None:
    with pytest.raises(CommandError, match="You set .* by hand"):
        do(timeline(), data, by="claude")


def test_claude_can_change_your_edit_when_asked() -> None:
    t = timeline()
    do(t, {"type": "remove_clip", "clip": "c3", "override": True}, by="claude")
    assert order(t) == ["c1", "c2"]


def test_you_can_change_claudes_edits_and_they_become_yours() -> None:
    t = timeline()
    do(t, {"type": "trim_clip", "clip": "c1", "out": 4}, by="claude")
    do(t, {"type": "trim_clip", "clip": "c1", "out": 3}, by="you")
    assert t.clip("c1").set_by == "you"


# Music


def test_add_soundtracks_up_to_four() -> None:
    t = timeline()
    for expected in ("m2", "m3", "m4"):
        assert do(t, {"type": "add_soundtrack"}) == f"Added soundtrack {expected}"
    with pytest.raises(CommandError, match="already 4"):
        do(t, {"type": "add_soundtrack"})


def test_place_music() -> None:
    t = timeline()
    label = do(t, {"type": "place_music", "source": "music/pads.wav", "track": "m1", "start": 10, "out": 5})
    assert [i.id for i in t.soundtrack("m1").items] == ["i1", "i3", "i2"]
    assert label == "Placed pads (i3) on m1 at 10s"


def test_place_music_refuses_overlap() -> None:
    with pytest.raises(CommandError, match="overlap low-tide"):
        do(timeline(), {"type": "place_music", "source": "x.wav", "track": "m1", "start": 9, "out": 5})


def test_move_music_to_another_track() -> None:
    t = timeline()
    do(t, {"type": "add_soundtrack"})
    label = do(t, {"type": "move_music", "item": "i1", "track": "m2", "start": 25})
    assert [i.id for i in t.soundtrack("m1").items] == ["i2"]
    assert t.soundtrack("m2").items[0].start == 25
    assert label == "Moved low-tide (i1) to m2 at 25s"


def test_move_music_refuses_overlap() -> None:
    with pytest.raises(CommandError, match="overlap"):
        do(timeline(), {"type": "move_music", "item": "i1", "start": 15})


def test_trim_music_keeps_start_and_checks_fades() -> None:
    t = timeline()
    do(t, {"type": "trim_music", "item": "i1", "in": 2, "out": 8, "fadeOut": 1})
    _, item = t.music_item("i1")
    assert (item.start, item.in_, item.out, item.fade_out) == (0, 2, 8, 1)
    with pytest.raises(CommandError, match="fades are longer"):
        do(t, {"type": "trim_music", "item": "i1", "fadeIn": 5, "fadeOut": 5})


def test_trim_music_longer_refuses_overlap() -> None:
    with pytest.raises(CommandError, match="overlap"):
        do(timeline(), {"type": "trim_music", "item": "i1", "out": 30})


def test_set_mix_on_clip_audio_and_soundtrack() -> None:
    t = timeline()
    assert do(t, {"type": "set_mix", "track": "clipAudio", "volume": 0.5}) == "Set clip audio to 50%"
    assert do(t, {"type": "set_mix", "track": "m1", "mute": True}) == "Muted soundtrack m1"
    assert t.audio.clip_audio.volume == 0.5
    assert t.soundtrack("m1").mute is True


def test_set_ducking() -> None:
    t = timeline()
    assert do(t, {"type": "set_ducking", "track": "m1", "on": True}) == "Set m1 to duck -12 dB under speech"
    assert do(t, {"type": "set_ducking", "track": "m1", "on": False}) == "Turned off ducking on m1"


def test_remove_soundtrack_and_its_songs() -> None:
    t = timeline()
    t.soundtrack("m1").items[1].set_by = None
    assert do(t, {"type": "remove_soundtrack", "track": "m1"}) == "Removed soundtrack m1 and its 2 songs"
    assert t.audio.soundtracks == []


# Groups


def test_run_all_names_the_failing_step() -> None:
    t = timeline()
    cmds = [parse({"type": "remove_clip", "clip": "c1"}), parse({"type": "remove_clip", "clip": "c9"})]
    with pytest.raises(CommandError, match=r"Step 2 \(remove_clip\)"):
        run_all(t, cmds, "claude")


def test_summarise() -> None:
    assert summarise(["Moved a"]) == "Moved a"
    assert summarise(["Moved a", "Moved b"]) == "Moved a, and 1 more edit"
    assert summarise(["a", "b", "c"]) == "a, and 2 more edits"
    assert summarise(["a", "b"], "Built a first cut") == "Built a first cut"


def test_models_unused_imports_stay_valid() -> None:
    # Guard that the fixtures above build real model objects.
    assert isinstance(timeline().sequence[0], Clip)
    assert isinstance(timeline().audio.soundtracks[0], Soundtrack)
    assert isinstance(timeline().audio.soundtracks[0].items[0], MusicItem)


# Framing follows the format

UHD = (3840, 2160)
MEDIA = {
    "v1": ("video", 20.0, "Harbour", UHD),
    "v2": ("video", 20.0, "Phone", (1080, 1920)),
}


def test_add_clip_frame_fills_the_format() -> None:
    t = Timeline(project="trip")
    run(t, parse({"type": "add_clip", "source": "v1"}), "you", MEDIA)
    assert t.sequence[0].crop == Crop()  # 16:9 shot in a 16:9 format: the whole shot
    run(t, parse({"type": "set_format", "aspect": "9:16", "width": 2160, "height": 3840}), "you", MEDIA)
    run(t, parse({"type": "add_clip", "source": "v1"}), "you", MEDIA)
    c = t.sequence[1].crop
    assert (c.h, round(c.w, 4), round(c.x + c.w / 2, 4)) == (1.0, 0.3164, 0.5)


def test_set_format_refits_every_frame_keeping_centre_and_zoom() -> None:
    t = Timeline(project="trip")
    run(t, parse({"type": "add_clip", "source": "v1", "crop": {"x": 0.5, "y": 0.5, "w": 0.5, "h": 0.5}}), "claude", MEDIA)
    run(t, parse({"type": "add_clip", "source": "v2"}), "claude", MEDIA)
    t.sequence[0].set_by = "you"
    label = run(t, parse({"type": "set_format", "aspect": "9:16", "width": 2160, "height": 3840}), "claude", MEDIA)
    assert label.endswith("and refitted 2 frames to it")
    a, b = t.sequence[0].crop, t.sequence[1].crop
    # Half-zoomed, centred at (0.75, 0.75): a half-height 9:16 frame around the same point.
    assert (a.h, round(a.x + a.w / 2, 3), round(a.y + a.h / 2, 3)) == (0.5, 0.75, 0.75)
    assert b == Crop()  # the phone shot is already 9:16
    assert t.sequence[0].set_by == "you"  # your frame was followed, not replaced
    run(t, parse({"type": "set_format", "aspect": "16:9", "width": 3840, "height": 2160}), "you", MEDIA)
    assert t.sequence[0].crop == Crop(x=0.5, y=0.5, w=0.5, h=0.5)


def test_set_format_same_shape_keeps_frames() -> None:
    t = Timeline(project="trip")
    run(t, parse({"type": "add_clip", "source": "v1", "crop": {"x": 0.1, "y": 0.1, "w": 0.5, "h": 0.4}}), "you", MEDIA)
    label = run(t, parse({"type": "set_format", "aspect": "16:9", "width": 1920, "height": 1080}), "you", MEDIA)
    assert "refitted" not in label
    assert t.sequence[0].crop == Crop(x=0.1, y=0.1, w=0.5, h=0.4)


def test_refit_clamps_inside_the_shot() -> None:
    from cutroom.framing import refit

    c = refit((3840, 2160), {"x": 0.9, "y": 0.0, "w": 0.1, "h": 0.1}, (3840, 2160), (2160, 3840))
    assert c["x"] + c["w"] <= 1 and c["y"] >= 0
    assert refit((3840, 2160), {"x": 0, "y": 0, "w": 1, "h": 1}, (3840, 2160), (2160, 2160)) == {
        "x": 0.2188, "y": 0.0, "w": 0.5625, "h": 1.0,
    }  # fmt: skip


def test_trimming_the_start_of_a_song_moves_it_as_one_edit() -> None:
    # The dashboard trims a song's start edge with trim_music + move_music in one request.
    t = timeline()
    run_all(t, [parse({"type": "trim_music", "item": "i1", "in": 4}), parse({"type": "move_music", "item": "i1", "start": 4})], "you")
    _, item = t.music_item("i1")
    assert (item.start, item.in_, item.out, item.end) == (4, 4, 10, 10)
    # Growing back to the left: move first, then trim.
    run_all(t, [parse({"type": "move_music", "item": "i1", "start": 1}), parse({"type": "trim_music", "item": "i1", "in": 1})], "you")
    _, item = t.music_item("i1")
    assert (item.start, item.in_, item.end) == (1, 1, 10)
