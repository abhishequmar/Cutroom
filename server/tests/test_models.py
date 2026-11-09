import pytest
from pydantic import ValidationError

from cutroom.models import Clip, Crop, MusicItem, Soundtrack, Timeline, next_id

BLUEPRINT_EXAMPLE = {
    "project": "harbour-trip",
    "version": 42,
    "format": {"aspect": "16:9", "width": 3840, "height": 2160, "fps": 25},
    "sequence": [
        {
            "id": "c4",
            "source": "A002_C007.MP4",
            "in": 31.40,
            "out": 50.00,
            "crop": {"x": 0.20, "y": 0.12, "w": 0.70, "h": 0.70},
            "speech": True,
            "setBy": "you",
        }
    ],
    "audio": {
        "clipAudio": {"volume": 1.0, "mute": False},
        "soundtracks": [
            {
                "id": "m1",
                "volume": 0.8,
                "mute": False,
                "duck": {"on": True, "amountDb": -12},
                "items": [
                    {
                        "id": "i1",
                        "source": "music/low-tide.wav",
                        "start": 0.0,
                        "in": 0.0,
                        "out": 48.0,
                        "fadeIn": 0.5,
                        "fadeOut": 1.0,
                    }
                ],
            },
            {"id": "m2", "volume": 0.6, "items": []},
        ],
    },
}


def song(id_: str, start: float, length: float) -> dict:
    return {"id": id_, "source": "s.wav", "start": start, "in": 0, "out": length}


def test_blueprint_example_round_trips() -> None:
    t = Timeline.model_validate(BLUEPRINT_EXAMPLE)
    assert t.sequence[0].in_ == 31.40
    assert t.sequence[0].set_by == "you"
    assert t.audio.soundtracks[0].duck.amount_db == -12
    data = t.to_json_data()
    assert data["sequence"][0]["in"] == 31.40
    assert data["sequence"][0]["setBy"] == "you"
    assert data["audio"]["clipAudio"] == {"volume": 1.0, "mute": False, "setBy": None}
    assert data["audio"]["soundtracks"][0]["items"][0]["fadeIn"] == 0.5
    assert Timeline.model_validate(data) == t


def test_defaults_for_a_new_timeline() -> None:
    t = Timeline(project="p")
    assert t.version == 0
    assert t.format.aspect == "16:9"
    assert t.sequence == []
    assert t.audio.soundtracks == []
    assert t.duration == 0


def test_clip_defaults_to_full_frame() -> None:
    c = Clip(id="c1", source="a.mp4", out=5)
    assert c.crop == Crop(x=0, y=0, w=1, h=1)
    assert c.set_by is None


@pytest.mark.parametrize(
    "crop",
    [
        {"x": -0.1, "y": 0, "w": 0.5, "h": 0.5},
        {"x": 0, "y": 0, "w": 0, "h": 0.5},
        {"x": 0, "y": 0, "w": 1.2, "h": 0.5},
        {"x": 0.6, "y": 0, "w": 0.5, "h": 0.5},
        {"x": 0, "y": 0.8, "w": 0.5, "h": 0.3},
    ],
)
def test_invalid_crops_are_refused(crop: dict) -> None:
    with pytest.raises(ValidationError):
        Crop.model_validate(crop)


def test_crop_touching_the_edge_is_fine() -> None:
    Crop(x=0.3, y=0.3, w=0.7, h=0.7)


@pytest.mark.parametrize("points", [{"in": 5, "out": 5}, {"in": 6, "out": 5}, {"in": -1, "out": 5}])
def test_clip_out_must_follow_in(points: dict) -> None:
    with pytest.raises(ValidationError):
        Clip.model_validate({"id": "c1", "source": "a.mp4", **points})


def test_unknown_fields_are_refused() -> None:
    with pytest.raises(ValidationError):
        Clip.model_validate({"id": "c1", "source": "a.mp4", "out": 4, "colour": "red"})


def test_bad_set_by_is_refused() -> None:
    with pytest.raises(ValidationError):
        Clip.model_validate({"id": "c1", "source": "a.mp4", "out": 4, "setBy": "someone"})


@pytest.mark.parametrize("bad_id", ["", "has space", "../x", "a" * 65])
def test_bad_ids_are_refused(bad_id: str) -> None:
    with pytest.raises(ValidationError):
        Clip(id=bad_id, source="a.mp4", out=4)


def test_music_fades_must_fit() -> None:
    with pytest.raises(ValidationError):
        MusicItem(id="i1", source="s.wav", start=0, out=2, fade_in=1.5, fade_out=1)


def test_overlapping_music_on_one_soundtrack_is_refused() -> None:
    with pytest.raises(ValidationError, match="before i1 ends"):
        Soundtrack.model_validate({"id": "m1", "items": [song("i1", 0, 10), song("i2", 9.5, 5)]})


def test_music_can_butt_up_against_the_next_song() -> None:
    track = Soundtrack.model_validate({"id": "m1", "items": [song("i2", 10, 5), song("i1", 0, 10)]})
    assert len(track.items) == 2


def test_overlap_check_uses_trimmed_length() -> None:
    # Song file is 60 s long but trimmed to 20–30 s, so it only covers 0–10 s on the timeline.
    item = {"id": "i1", "source": "s.wav", "start": 0, "in": 20, "out": 30}
    Soundtrack.model_validate({"id": "m1", "items": [item, song("i2", 10, 5)]})


def test_at_most_four_soundtracks() -> None:
    data = {"project": "p", "audio": {"soundtracks": [{"id": f"m{n}"} for n in range(1, 6)]}}
    with pytest.raises(ValidationError):
        Timeline.model_validate(data)


def test_ids_are_unique_across_the_timeline() -> None:
    data = {
        "project": "p",
        "sequence": [{"id": "x1", "source": "a.mp4", "out": 3}],
        "audio": {"soundtracks": [{"id": "x1"}]},
    }
    with pytest.raises(ValidationError, match="more than once"):
        Timeline.model_validate(data)


def test_lookups_by_id_and_timing() -> None:
    t = Timeline.model_validate(
        {
            "project": "p",
            "sequence": [
                {"id": "c1", "source": "a.mp4", "in": 2, "out": 6},
                {"id": "c2", "source": "b.mp4", "in": 0, "out": 3.5},
            ],
            "audio": {"soundtracks": [{"id": "m1", "items": [song("i1", 1, 4)]}]},
        }
    )
    assert t.clip("c2").source == "b.mp4"
    assert t.clip("nope") is None
    assert t.soundtrack("m1").id == "m1"
    track, item = t.music_item("i1")
    assert (track.id, item.end) == ("m1", 5)
    assert t.duration == pytest.approx(7.5)
    assert t.clip_starts() == {"c1": 0, "c2": 4}


def test_next_id() -> None:
    t = Timeline.model_validate(
        {
            "project": "p",
            "sequence": [
                {"id": "c1", "source": "a.mp4", "out": 3},
                {"id": "c9", "source": "a.mp4", "out": 3},
            ],
        }
    )
    assert next_id(t, "c") == "c10"
    assert next_id(t, "i") == "i1"
