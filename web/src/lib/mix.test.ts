import { describe, expect, it } from "vitest";
import {
  dbToGain,
  duckDepth,
  fadeGain,
  itemsNear,
  rangesWithin,
  songTime,
  speechOnTimeline,
  trackGain,
  DUCK_ATTACK,
  DUCK_RELEASE,
} from "./mix";
import type { Clip, MusicItem, Soundtrack, Timeline } from "./types";

const song = (extra: Partial<MusicItem> = {}): MusicItem => ({
  id: "i1",
  source: "s1",
  start: 10,
  in: 5,
  out: 25,
  fadeIn: 0,
  fadeOut: 0,
  setBy: null,
  ...extra,
});

const clip = (id: string, source: string, len: number, extra: Partial<Clip> = {}): Clip => ({
  id,
  source,
  in: 0,
  out: len,
  crop: { x: 0, y: 0, w: 1, h: 1 },
  speech: false,
  setBy: null,
  ...extra,
});

const track = (items: MusicItem[], extra: Partial<Soundtrack> = {}): Soundtrack => ({
  id: "m1",
  volume: 0.8,
  mute: false,
  duck: { on: false, amountDb: -12 },
  items,
  setBy: null,
  ...extra,
});

const timeline = (sequence: Clip[], soundtracks: Soundtrack[] = []): Timeline => ({
  project: "p",
  version: 1,
  format: { aspect: "16:9", width: 3840, height: 2160, fps: 25 },
  sequence,
  audio: { clipAudio: { volume: 1, mute: false, setBy: null }, soundtracks },
});

describe("fades", () => {
  it("is silent outside the song and full in the middle", () => {
    const s = song();
    expect(fadeGain(s, 9.9, 100)).toBe(0);
    expect(fadeGain(s, 15, 100)).toBe(1);
    expect(fadeGain(s, 30.1, 100)).toBe(0);
  });

  it("ramps linearly through fades", () => {
    const s = song({ fadeIn: 2, fadeOut: 4 });
    expect(fadeGain(s, 11, 100)).toBeCloseTo(0.5);
    expect(fadeGain(s, 28, 100)).toBeCloseTo(0.5);
  });

  it("fades music out over the last 2 s of the video when it runs past the end", () => {
    const s = song(); // 10–30
    expect(fadeGain(s, 19, 20)).toBeCloseTo(0.5);
    expect(fadeGain(s, 17, 20)).toBe(1);
    expect(fadeGain(s, 20, 20)).toBe(0);
    // Ends before the video: no extra fade.
    expect(fadeGain(s, 29, 40)).toBe(1);
  });

  it("maps timeline time into the song", () => {
    expect(songTime(song(), 12)).toBe(7);
  });
});

describe("speech on the timeline", () => {
  it("maps speech ranges through each clip's in-point and start", () => {
    const t = timeline([clip("c1", "v1", 10), clip("c2", "v2", 10, { in: 20, out: 30 })]);
    const ranges = speechOnTimeline(t, (src) => (src === "v2" ? [[18, 22], [26, 40]] : null), 0);
    expect(ranges).toEqual([
      [10, 12],
      [16, 20],
    ]);
  });

  it("falls back to the whole clip when only its speech flag is known", () => {
    const t = timeline([clip("c1", "v1", 4, { speech: true }), clip("c2", "v2", 3)]);
    expect(speechOnTimeline(t, () => null)).toEqual([[0, 4]]);
  });

  it("bridges short gaps between words", () => {
    const t = timeline([clip("c1", "v1", 20)]);
    const ranges = speechOnTimeline(t, () => [[1, 2], [2.5, 3], [6, 7]], 1);
    expect(ranges).toEqual([
      [1, 3],
      [6, 7],
    ]);
  });
});

describe("ducking", () => {
  const ranges: [number, number][] = [[5, 8]];

  it("dips ahead of speech, holds through it and comes back after", () => {
    expect(duckDepth(ranges, 4)).toBe(0);
    expect(duckDepth(ranges, 5 - DUCK_ATTACK / 2)).toBeCloseTo(0.5);
    expect(duckDepth(ranges, 6)).toBe(1);
    expect(duckDepth(ranges, 8 + DUCK_RELEASE / 2)).toBeCloseTo(0.5);
    expect(duckDepth(ranges, 9)).toBe(0);
  });

  it("lowers the track by its amount only when ducking is on and clip audio is heard", () => {
    const on = { volume: 0.5, mute: false, duck: { on: true, amountDb: -12 } };
    expect(trackGain(on, 1, true)).toBeCloseTo(0.5 * dbToGain(-12));
    expect(trackGain(on, 1, false)).toBe(0.5);
    expect(trackGain({ ...on, duck: { on: false, amountDb: -12 } }, 1, true)).toBe(0.5);
    expect(trackGain({ ...on, mute: true }, 0, true)).toBe(0);
  });

  it("finds the stripes that fall inside a song", () => {
    expect(rangesWithin([[0, 12], [20, 40]], song())).toEqual([
      [0, 2],
      [10, 20],
    ]);
  });
});

it("lists songs playing or about to start", () => {
  const t = timeline([], [track([song(), song({ id: "i2", start: 40, in: 0, out: 10 })])]);
  expect(itemsNear(t, 12, 3).map((x) => x.item.id)).toEqual(["i1"]);
  expect(itemsNear(t, 37.5, 3).map((x) => x.item.id)).toEqual(["i2"]);
  expect(itemsNear(t, 31, 3)).toEqual([]);
});
