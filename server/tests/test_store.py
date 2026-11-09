import json
import threading
from pathlib import Path

import pytest

from cutroom.models import Clip, Format, Timeline
from cutroom.store import HistoryEntry, Store, StoreError, undo_stacks


def add_clip(clip_id: str, out: float = 5):
    def change(t: Timeline) -> None:
        t.sequence.append(Clip(id=clip_id, source=f"{clip_id}.mp4", out=out))

    return change


def ids(store: Store) -> list[str]:
    return [c.id for c in store.timeline().sequence]


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store.create(tmp_path, "trip")


def test_create_writes_version_zero(tmp_path: Path) -> None:
    s = Store.create(tmp_path, "trip", format=Format(aspect="9:16", width=1080, height=1920))
    root = tmp_path / "trip"
    assert s.version == 0
    data = json.loads((root / "timeline.json").read_text(encoding="utf-8"))
    assert data["project"] == "trip"
    assert data["version"] == 0
    assert data["format"]["aspect"] == "9:16"
    assert (root / "versions" / "000000.json").is_file()
    assert [e.kind for e in s.history()] == ["create"]


def test_create_refuses_existing_project(store: Store, tmp_path: Path) -> None:
    with pytest.raises(StoreError, match="already exists"):
        Store.create(tmp_path, "trip")


@pytest.mark.parametrize("name", ["", "../escape", "Trip", "a b", "-x", "x" * 65])
def test_unsafe_project_names_are_refused(tmp_path: Path, name: str) -> None:
    with pytest.raises(StoreError):
        Store.create(tmp_path, name)


def test_open_missing_project(tmp_path: Path) -> None:
    with pytest.raises(StoreError, match="No project"):
        Store.open(tmp_path, "nothing")


def test_each_edit_is_a_new_version(store: Store) -> None:
    e1 = store.apply(add_clip("c1"), "claude", "Added c1")
    e2 = store.apply(add_clip("c2"), "you", "Added c2")
    assert (e1.version, e2.version) == (1, 2)
    assert store.version == 2
    assert ids(store) == ["c1", "c2"]
    assert store.get_version(1).version == 1
    assert [c.id for c in store.get_version(1).sequence] == ["c1"]
    assert [(e.version, e.who, e.label) for e in store.history(since=0)] == [
        (1, "claude", "Added c1"),
        (2, "you", "Added c2"),
    ]


def test_change_can_return_a_new_timeline(store: Store) -> None:
    store.apply(lambda t: t.model_copy(update={"sequence": [Clip(id="c1", source="a", out=2)]}), "app", "x")
    assert ids(store) == ["c1"]


def test_invalid_change_is_not_saved(store: Store, tmp_path: Path) -> None:
    store.apply(add_clip("c1"), "claude", "Added c1")

    def overlap(t: Timeline) -> None:
        # In-place edits skip validation; the store must still catch them.
        t.sequence[0].in_ = 10

    with pytest.raises(StoreError, match="must be after in"):
        store.apply(overlap, "claude", "bad trim")
    assert store.version == 1
    assert store.timeline().sequence[0].out == 5
    assert not (tmp_path / "trip" / "versions" / "000002.json").exists()


def test_change_that_raises_is_not_saved(store: Store) -> None:
    def boom(t: Timeline) -> None:
        t.sequence.append(Clip(id="c1", source="a", out=1))
        raise RuntimeError("nope")

    with pytest.raises(RuntimeError):
        store.apply(boom, "claude", "x")
    assert store.version == 0
    assert ids(store) == []


def test_duplicate_ids_are_refused(store: Store) -> None:
    store.apply(add_clip("c1"), "claude", "Added c1")
    with pytest.raises(StoreError, match="more than once"):
        store.apply(add_clip("c1"), "claude", "Added c1 again")


def test_project_and_version_cannot_be_overwritten_by_a_change(store: Store) -> None:
    def tamper(t: Timeline) -> None:
        t.project = "other"
        t.version = 99

    store.apply(tamper, "claude", "x")
    t = store.timeline()
    assert (t.project, t.version) == ("trip", 1)


def test_timeline_returns_a_copy(store: Store) -> None:
    t = store.timeline()
    t.sequence.append(Clip(id="c1", source="a", out=1))
    assert ids(store) == []


def test_undo_and_redo_make_new_versions(store: Store) -> None:
    store.apply(add_clip("c1"), "claude", "Added c1")
    store.apply(add_clip("c2"), "you", "Added c2")
    assert store.can_undo().label == "Added c2"

    u = store.undo("you")
    assert (u.version, u.kind, u.target, u.label) == (3, "undo", 2, "Undid: Added c2")
    assert ids(store) == ["c1"]

    store.undo("claude")
    assert ids(store) == []
    assert store.version == 4
    assert store.can_undo() is None
    with pytest.raises(StoreError, match="Nothing to undo"):
        store.undo("you")

    r = store.redo("you")
    assert (r.version, r.target, r.label) == (5, 1, "Redid: Added c1")
    assert ids(store) == ["c1"]
    store.redo("you")
    assert ids(store) == ["c1", "c2"]
    assert store.can_redo() is None
    with pytest.raises(StoreError, match="Nothing to redo"):
        store.redo("you")

    # Every step is kept.
    assert [e.kind for e in store.history()] == ["create", "edit", "edit", "undo", "undo", "redo", "redo"]


def test_new_edit_clears_redo(store: Store) -> None:
    store.apply(add_clip("c1"), "claude", "Added c1")
    store.undo("you")
    assert store.can_redo() is not None
    store.apply(add_clip("c3"), "you", "Added c3")
    assert store.can_redo() is None
    assert store.can_undo().label == "Added c3"


def test_undo_after_redo_steps_back_again(store: Store) -> None:
    store.apply(add_clip("c1"), "claude", "Added c1")
    store.undo("you")
    store.redo("you")
    store.undo("you")
    assert ids(store) == []


def test_reopen_restores_timeline_and_undo(store: Store, tmp_path: Path) -> None:
    store.apply(add_clip("c1"), "claude", "Added c1")
    store.apply(add_clip("c2"), "you", "Added c2")
    store.undo("you")

    again = Store.open(tmp_path, "trip")
    assert again.version == 3
    assert ids(again) == ["c1"]
    assert again.can_undo().label == "Added c1"
    assert again.can_redo().label == "Added c2"
    again.redo("you")
    assert ids(again) == ["c1", "c2"]


def test_reopen_recovers_when_timeline_json_is_damaged(store: Store, tmp_path: Path) -> None:
    store.apply(add_clip("c1"), "claude", "Added c1")
    (tmp_path / "trip" / "timeline.json").write_text("{ half writ", encoding="utf-8")
    again = Store.open(tmp_path, "trip")
    assert again.version == 1
    assert ids(again) == ["c1"]


def test_reopen_ignores_a_torn_history_line(store: Store, tmp_path: Path) -> None:
    store.apply(add_clip("c1"), "claude", "Added c1")
    with (tmp_path / "trip" / "history.jsonl").open("a", encoding="utf-8") as f:
        f.write('{"version": 2, "ki')
    again = Store.open(tmp_path, "trip")
    assert again.version == 1
    again.apply(add_clip("c2"), "you", "Added c2")
    assert Store.open(tmp_path, "trip").version == 2


def test_get_version_out_of_range(store: Store) -> None:
    with pytest.raises(StoreError, match="no version 5"):
        store.get_version(5)


def test_concurrent_edits_all_land(store: Store) -> None:
    def worker(n: int) -> None:
        for k in range(10):
            store.apply(add_clip(f"t{n}x{k}", out=1), "claude" if n % 2 else "you", f"add {n}.{k}")

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert store.version == 40
    assert len(ids(store)) == 40
    assert [e.version for e in store.history()] == list(range(41))


def entry(version: int, kind: str, target: int | None = None) -> HistoryEntry:
    return HistoryEntry(version=version, kind=kind, who="you", label="", at="", target=target)


def test_undo_stacks_replay() -> None:
    history = [
        entry(0, "create"),
        entry(1, "edit"),
        entry(2, "edit"),
        entry(3, "undo", 2),
        entry(4, "edit"),
        entry(5, "undo", 4),
    ]
    assert undo_stacks(history) == ([1], [4])
