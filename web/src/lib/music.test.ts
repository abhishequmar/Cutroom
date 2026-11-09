import { describe, expect, it } from "vitest";
import {
  barsOnTimeline,
  freeStart,
  moveSong,
  musicSnapPoints,
  nextId,
  overlapping,
  placeCommands,
  trimCommands,
  trimSong,
  withSong,
} from "./music";
import type { Clip, MusicItem, Soundtrack, Timeline } from "./types";

const song = (id: string, start: number, len: number, extra: Partial<MusicItem> = {}): MusicItem => ({
  id,
  source: "s1",
  start,
  in: 0,
  out: len,
  fadeIn: 0,
  fadeOut: 0,
  setBy: null,
  ...extra,
});

const track = (id: string, items: MusicItem[]): Soundtrack => ({
  id,
  volume: 0.8,
  mute: false,
  duck: { on: false, amountDb: -12 },
  items,
  setBy: null,
});

const clip = (id: string, len: number): Clip => ({
  id,
  source: "v1",
  in: 0,
  out: len,
  crop: { x: 0, y: 0, w: 1, h: 1 },
  speech: false,
  setBy: null,
});

const timeline = (sequence: Clip[], soundtracks: Soundtrack[]): Timeline => ({
  project: "p",
  version: 1,
  format: { aspect: "16:9", width: 3840, height: 2160, fps: 25 },
  sequence,
  audio: { clipAudio: { volume: 1, mute: false, setBy: null }, soundtracks },
});

describe("placing", () => {
  it("picks IDs the way the server does", () => {
    const t = timeline([clip("c1", 5)], [track("m2", [song("i7", 0, 5)])]);
    expect(nextId(t, "m")).toBe("m3");
    expect(nextId(t, "i")).toBe("i8");
  });

  it("finds the first gap a song fits in", () => {
    const items = [song("a", 0, 10), song("b", 12, 5)];
    expect(freeStart(items, 3, 4)).toBe(17);
    expect(freeStart(items, 3, 2)).toBe(10);
    expect(freeStart(items, 20, 4)).toBe(20);
  });

  it("places on the picked soundtrack, after a song in the way", () => {
    const t = timeline([], [track("m1", [song("i1", 0, 10)])]);
    const plan = placeCommands(t, "s2", 30, "m1", 4.01);
    expect(plan).toEqual({ commands: [{ type: "place_music", source: "s2", track: "m1", start: 10 }], track: "m1", start: 10 });
  });

  it("adds a soundtrack in the same edit when there is none", () => {
    const plan = placeCommands(timeline([], []), "s2", 30, null, 2);
    expect(plan?.commands).toEqual([{ type: "add_soundtrack" }, { type: "place_music", source: "s2", track: "m1", start: 2 }]);
  });

  it("refuses a fifth soundtrack", () => {
    const t = timeline([], ["m1", "m2", "m3", "m4"].map((id) => track(id, [])));
    expect(placeCommands(t, "s1", 10, null, 0)).toBeNull();
  });
});

describe("moving", () => {
  const t = timeline([clip("c1", 10), clip("c2", 6)], [track("m1", [song("i1", 2, 5), song("i2", 20, 5)])]);
  const points = musicSnapPoints(t, "i1", null);
  const tol = 0.2;

  it("snaps the start to a cut", () => {
    const r = moveSong(t.audio.soundtracks[0].items[0], t.audio.soundtracks[0], 7.9, points, tol, 25);
    expect(r.start).toBe(10);
    expect(r.snap?.kind).toBe("cut");
  });

  it("snaps the end to a cut", () => {
    // Ends at 7 now; drag 8.9 s so the end nears 16 (the end of the video).
    const r = moveSong(t.audio.soundtracks[0].items[0], t.audio.soundtracks[0], 8.9, points, tol, 25);
    expect(r.start).toBe(11);
  });

  it("lands on whole frames otherwise and reports a song in the way", () => {
    const r = moveSong(t.audio.soundtracks[0].items[0], t.audio.soundtracks[0], 15.013, points, 0, 25);
    expect(r.start).toBe(17);
    expect(r.blocked?.id).toBe("i2");
  });

  it("finds overlaps on another soundtrack", () => {
    expect(overlapping([song("x", 0, 5)], 4.99, 8)?.id).toBe("x");
    expect(overlapping([song("x", 0, 5)], 5, 8)).toBeNull();
  });

  it("moves a song between soundtracks for the preview", () => {
    const tracks = [track("m1", [song("i1", 0, 5)]), track("m2", [song("i2", 10, 5)])];
    const out = withSong(tracks, "i1", { start: 2 }, "m2");
    expect(out[0].items).toEqual([]);
    expect(out[1].items.map((i) => [i.id, i.start])).toEqual([
      ["i1", 2],
      ["i2", 10],
    ]);
  });
});

describe("trimming", () => {
  const opts = { duration: 60, neighbours: [song("prev", 0, 8), song("next", 30, 5)], points: [], bars: [], tolerance: 0, fps: 25 };

  it("moves the start with the in-point, stopping at the song before", () => {
    const it = song("i1", 10, 10, { in: 5, out: 15 });
    const r = trimSong(it, "in", -1, opts);
    expect([r.start, r.in, r.out]).toEqual([9, 4, 15]);
    const far = trimSong(it, "in", -4, opts);
    expect([far.start, far.in, far.limited]).toEqual([8, 3, true]);
  });

  it("can't trim the start before the song begins", () => {
    const it = song("i1", 10, 10, { in: 1, out: 11 });
    const r = trimSong(it, "in", -5, { ...opts, neighbours: [] });
    expect([r.start, r.in, r.limited]).toEqual([9, 0, true]);
  });

  it("stops the end at the next song and at the end of the file", () => {
    const it = song("i1", 10, 10, { in: 5, out: 15 });
    expect(trimSong(it, "out", 50, opts).out).toBe(25);
    const free = trimSong(it, "out", 100, { ...opts, neighbours: [] });
    expect([free.out, free.limited]).toEqual([60, true]);
  });

  it("snaps an edge to a bar of the song", () => {
    const it = song("i1", 10, 10, { in: 5, out: 15 });
    const r = trimSong(it, "out", 1.9, { ...opts, tolerance: 0.2, bars: [17] });
    expect(r.out).toBe(17);
    expect(r.snap?.kind).toBe("bar");
  });

  it("orders commands so a song never overlaps in between", () => {
    const it = song("i1", 10, 10, { in: 5, out: 15 });
    expect(trimCommands(it, { start: 9, in: 4, out: 15 })).toEqual([
      { type: "move_music", item: "i1", start: 9 },
      { type: "trim_music", item: "i1", in: 4 },
    ]);
    expect(trimCommands(it, { start: 11, in: 6, out: 15 })).toEqual([
      { type: "trim_music", item: "i1", in: 6 },
      { type: "move_music", item: "i1", start: 11 },
    ]);
    expect(trimCommands(it, it)).toEqual([]);
  });

  it("shortens fades that no longer fit", () => {
    const it = song("i1", 0, 10, { fadeIn: 4, fadeOut: 4 });
    expect(trimCommands(it, { start: 0, in: 0, out: 4 })).toEqual([
      { type: "trim_music", item: "i1", out: 4, fadeIn: 2, fadeOut: 2 },
    ]);
  });
});

it("puts a song's bars on the timeline", () => {
  expect(barsOnTimeline(song("i1", 10, 10, { in: 4, out: 14 }), [2, 4, 8, 14, 16])).toEqual([10, 14, 20]);
});
