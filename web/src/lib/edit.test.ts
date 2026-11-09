import { describe, expect, it } from "vitest";
import {
  changedIds,
  dropIndex,
  dropPoint,
  moveCommand,
  reorder,
  snapPoints,
  tickStep,
  trimCommand,
  trimEdge,
  type TrimLimits,
} from "./edit";
import type { Clip, Timeline } from "./types";

const clip = (id: string, len: number, extra: Partial<Clip> = {}): Clip => ({
  id,
  source: "v1",
  in: 0,
  out: len,
  crop: { x: 0, y: 0, w: 1, h: 1 },
  speech: false,
  setBy: null,
  ...extra,
});

const timeline = (sequence: Clip[], songs: { id: string; start: number }[] = []): Timeline => ({
  project: "p",
  version: 1,
  format: { aspect: "16:9", width: 3840, height: 2160, fps: 25 },
  sequence,
  audio: {
    clipAudio: { volume: 1, mute: false, setBy: null },
    soundtracks: [
      {
        id: "m1",
        volume: 1,
        mute: false,
        duck: { on: false, amountDb: -12 },
        setBy: null,
        items: songs.map((s) => ({ ...s, source: "s1", in: 0, out: 10, fadeIn: 0, fadeOut: 0, setBy: null })),
      },
    ],
  },
});

// a: 0–4, b: 4–6, c: 6–12, d: 12–14
const seq = [clip("a", 4), clip("b", 2), clip("c", 6), clip("d", 2)];

describe("reorder", () => {
  it("drops past the middle of a clip after it", () => {
    expect(dropIndex(seq, "a", 0.5)).toBe(0);
    expect(dropIndex(seq, "a", 5.1)).toBe(1); // past b's middle (5)
    expect(dropIndex(seq, "a", 9.5)).toBe(2); // past c's middle (9)
    expect(dropIndex(seq, "a", 99)).toBe(3);
    expect(dropIndex(seq, "d", 0)).toBe(0);
    expect(dropIndex(seq, "d", 3)).toBe(1);
  });

  it("puts the marker at the cut it will land on", () => {
    expect(dropPoint(seq, "a", 0)).toBe(4); // before b
    expect(dropPoint(seq, "a", 3)).toBe(14); // at the end
    expect(dropPoint(seq, "c", 2)).toBe(12); // before d
  });

  it("makes a move command by ID, or none when nothing moves", () => {
    expect(moveCommand(seq, "a", 0)).toBeNull();
    expect(moveCommand(seq, "c", 2)).toBeNull();
    expect(moveCommand(seq, "a", 3)).toEqual({ type: "move_clip", clip: "a", after: "d" });
    expect(moveCommand(seq, "d", 0)).toEqual({ type: "move_clip", clip: "d", before: "a" });
    expect(moveCommand(seq, "b", 2)).toEqual({ type: "move_clip", clip: "b", after: "c" });
    expect(moveCommand([seq[0]], "a", 1)).toBeNull();
  });

  it("reorders a list the same way the server will", () => {
    expect(reorder(seq, "b", 2).map((c) => c.id)).toEqual(["a", "c", "b", "d"]);
    expect(reorder(seq, "d", 0).map((c) => c.id)).toEqual(["d", "a", "b", "c"]);
    expect(reorder(seq, "zz", 0).map((c) => c.id)).toEqual(["a", "b", "c", "d"]);
  });
});

describe("trim", () => {
  const limits: TrimLimits = { duration: 20, minLength: 0.2, fps: 25, tolerance: 0 };
  const c = clip("x", 0, { in: 5, out: 10 });

  it("rounds a free drag to whole frames", () => {
    expect(trimEdge(c, "out", 1.013, limits)).toMatchObject({ in: 5, out: 11.0, snap: null, limited: false });
    expect(trimEdge(c, "in", 0.53, limits)).toMatchObject({ in: 5.52, out: 10 });
  });

  it("stops at the ends of the source", () => {
    expect(trimEdge(c, "in", -9, limits)).toMatchObject({ in: 0, limited: true });
    expect(trimEdge(c, "out", 30, limits)).toMatchObject({ out: 20, limited: true });
  });

  it("keeps a minimum length", () => {
    expect(trimEdge(c, "out", -10, limits)).toMatchObject({ out: 5.2, limited: true });
    expect(trimEdge(c, "in", 10, limits)).toMatchObject({ in: 9.8, limited: true });
  });

  it("can't grow past the out point when the source length is unknown", () => {
    expect(trimEdge(c, "out", 3, { ...limits, duration: null })).toMatchObject({ out: 10 });
  });

  it("snaps to the nearest point in range", () => {
    const pts = [
      { at: 11.9, kind: "scene" as const },
      { at: 12.05, kind: "playhead" as const },
      { at: 4, kind: "speech" as const },
    ];
    const snapped = trimEdge(c, "out", 2, { ...limits, tolerance: 0.2 }, pts);
    expect(snapped).toMatchObject({ out: 12.05, snap: { kind: "playhead" } });
    expect(trimEdge(c, "out", 2.5, { ...limits, tolerance: 0.2 }, pts).snap).toBeNull();
    // A point the edge can't reach is ignored.
    expect(trimEdge(c, "in", -0.9, { ...limits, tolerance: 2 }, [{ at: 10, kind: "scene" }]).snap).toBeNull();
  });

  it("maps the playhead and songs into source time", () => {
    // Clip at 6 s on the timeline showing 5–10 of its source.
    const pts = snapPoints(c, 6, 20, { scenes: [[0, 7.5], [7.5, 20]], speechRanges: [[3, 8]] }, 9, [7, 30]);
    expect(pts).toEqual([
      { at: 0, kind: "source" },
      { at: 20, kind: "source" },
      { at: 7.5, kind: "scene" },
      { at: 3, kind: "speech" },
      { at: 8, kind: "speech" },
      { at: 8, kind: "playhead" },
      { at: 6, kind: "music" },
    ]);
  });

  it("sends only the edge that changed", () => {
    expect(trimCommand({ id: "c1", in: 1, out: 4 }, { in: 1, out: 4 })).toBeNull();
    expect(trimCommand({ id: "c1", in: 1, out: 4 }, { in: 1.5, out: 4 })).toEqual({ type: "trim_clip", clip: "c1", in: 1.5 });
    expect(trimCommand({ id: "c1", in: 1, out: 4 }, { in: 1, out: 3 })).toEqual({ type: "trim_clip", clip: "c1", out: 3 });
  });
});

describe("changedIds", () => {
  it("flags new, trimmed and reframed clips", () => {
    const prev = timeline(seq);
    const next = timeline([
      seq[0],
      { ...seq[1], out: 1.5 },
      { ...seq[2], crop: { x: 0.2, y: 0, w: 0.5, h: 1 } },
      seq[3],
      clip("e", 3),
    ]);
    expect(changedIds(prev, next)).toEqual(["b", "c", "e"]);
  });

  it("flags only the clip that moved, not the ones it pushed aside", () => {
    expect(changedIds(timeline(seq), timeline(reorder(seq, "a", 3)))).toEqual(["a"]);
    expect(changedIds(timeline(seq), timeline(reorder(seq, "d", 0)))).toEqual(["d"]);
    expect(changedIds(timeline(seq), timeline(seq))).toEqual([]);
  });

  it("flags songs that were placed or moved", () => {
    const prev = timeline(seq, [{ id: "i1", start: 0 }, { id: "i2", start: 20 }]);
    const next = timeline(seq, [{ id: "i1", start: 0 }, { id: "i2", start: 22 }, { id: "i3", start: 40 }]);
    expect(changedIds(prev, next)).toEqual(["i2", "i3"]);
  });

  it("treats everything as new without a previous timeline", () => {
    expect(changedIds(null, timeline(seq.slice(0, 2)))).toEqual(["a", "b"]);
  });
});

describe("tickStep", () => {
  it("keeps labels apart as you zoom", () => {
    expect(tickStep(200)).toBe(0.5);
    expect(tickStep(56)).toBe(1);
    expect(tickStep(12)).toBe(5);
    expect(tickStep(1)).toBe(60);
  });
});
