/**
 * Timeline editing maths for the dashboard: where a dragged clip lands, how far an
 * edge can be trimmed and what it snaps to, and which items an edit touched. Pure,
 * so it is tested without a browser (`npm test`).
 *
 * The video track is a sequence with no gaps: trimming a clip ripples everything after
 * it, so a clip's start on the timeline stays put and only its length changes.
 */

import { clipLength, speedOf, type Timed } from "./speed";
import type { Clip, Crop, Timeline } from "./types";

export type Edge = "in" | "out";

// Reorder

/**
 * Where a clip dragged to timeline time `t` would go, as an index into the sequence
 * without it: past the middle of a clip means after it.
 */
export function dropIndex(clips: readonly (Timed & Pick<Clip, "id">)[], dragged: string, t: number): number {
  let at = 0;
  let idx = 0;
  for (const c of clips) {
    const len = clipLength(c);
    if (c.id !== dragged && at + len / 2 < t) idx++;
    at += len;
  }
  return idx;
}

/** Timeline time where the drop marker for `idx` sits, against the sequence as it is now. */
export function dropPoint(clips: readonly (Timed & Pick<Clip, "id">)[], dragged: string, idx: number): number {
  let at = 0;
  let seen = 0;
  for (const c of clips) {
    if (c.id !== dragged) {
      if (seen === idx) return at;
      seen++;
    }
    at += clipLength(c);
  }
  return at;
}

/** The list with `id` moved to `idx` (an index into the list without it). */
export function reorder<T extends { id: string }>(list: readonly T[], id: string, idx: number): T[] {
  const item = list.find((x) => x.id === id);
  if (!item) return [...list];
  const rest = list.filter((x) => x.id !== id);
  const at = Math.max(0, Math.min(idx, rest.length));
  return [...rest.slice(0, at), item, ...rest.slice(at)];
}

export type MoveCommand = { type: "move_clip"; clip: string; after: string } | { type: "move_clip"; clip: string; before: string };

/** The `move_clip` command that puts `id` at `idx`, or null when it is already there. */
export function moveCommand(list: readonly { id: string }[], id: string, idx: number): MoveCommand | null {
  const from = list.findIndex((x) => x.id === id);
  if (from < 0 || list.length < 2) return null;
  const rest = list.filter((x) => x.id !== id);
  const at = Math.max(0, Math.min(idx, rest.length));
  if (at === from) return null;
  return at > 0 ? { type: "move_clip", clip: id, after: rest[at - 1].id } : { type: "move_clip", clip: id, before: rest[0].id };
}

// Trim

export type SnapKind = "playhead" | "scene" | "speech" | "source" | "music" | "bar";

export interface SnapPoint {
  /** Seconds inside the source. */
  at: number;
  kind: SnapKind;
}

export interface TrimResult {
  in: number;
  out: number;
  snap: SnapPoint | null;
  /** The edge stopped at the start or end of the source, or at the shortest clip allowed. */
  limited: boolean;
}

export interface TrimLimits {
  /** Length of the source file; null when unknown (the out edge then can't grow). */
  duration: number | null;
  /** Shortest clip allowed, seconds. */
  minLength: number;
  fps: number;
  /** Snap distance, seconds. 0 turns snapping off. */
  tolerance: number;
}

export function roundToFrame(t: number, fps: number): number {
  const rate = fps > 0 ? fps : 25;
  return Math.round(t * rate) / rate;
}

/**
 * Drag one edge of `clip` by `delta` timeline seconds. The new edge snaps to the nearest
 * point within the tolerance, otherwise to a whole frame, and always stays inside the
 * source with at least `minLength` (timeline seconds) of clip left. On a clip at another
 * speed, the edge moves `delta × speed` through the source, and frames are timeline frames.
 */
export function trimEdge(
  clip: Timed,
  edge: Edge,
  delta: number,
  limits: TrimLimits,
  points: readonly SnapPoint[] = [],
): TrimResult {
  const speed = speedOf(clip);
  const min = Math.max(limits.minLength, 1 / Math.max(1, limits.fps)) * speed;
  const [lo, hi] =
    edge === "in"
      ? [0, clip.out - min]
      : [clip.in + min, limits.duration ?? Math.max(clip.out, clip.in + min)];
  const raw = (edge === "in" ? clip.in : clip.out) + delta * speed;

  let snap: SnapPoint | null = null;
  if (limits.tolerance > 0) {
    let best = limits.tolerance * speed;
    for (const p of points) {
      const d = Math.abs(p.at - raw);
      if (d <= best && p.at >= lo - 1e-6 && p.at <= hi + 1e-6) {
        best = d;
        snap = p;
      }
    }
  }
  let value = snap ? snap.at : roundToFrame(raw, limits.fps / speed);
  // Frame rounding can step just past a limit; the limits themselves need not sit on a frame.
  const limited = value < lo - 1e-9 || value > hi + 1e-9;
  value = Math.min(Math.max(value, lo), hi);
  if (limited) snap = null;
  const r = (x: number) => Math.round(x * 1000) / 1000;
  return edge === "in"
    ? { in: r(value), out: clip.out, snap, limited }
    : { in: clip.in, out: r(value), snap, limited };
}

/** Source-time ranges from a clip's analysis, as `GET /media/{id}/analysis` sends them. */
export interface SourceMarks {
  scenes?: [number, number][];
  speechRanges?: [number, number][];
}

/**
 * Points an edge of `clip` can snap to, in source seconds: the ends of the source, scene
 * changes and the edges of speech, plus the playhead, the edges of songs and the bars
 * of songs (all timeline seconds), mapped through where the clip starts on the timeline (`start`).
 */
export function snapPoints(
  clip: Timed,
  start: number,
  duration: number | null,
  marks: SourceMarks | null,
  playhead: number | null,
  music: readonly number[] = [],
  bars: readonly number[] = [],
): SnapPoint[] {
  const pts: SnapPoint[] = [{ at: 0, kind: "source" }];
  if (duration !== null) pts.push({ at: duration, kind: "source" });
  for (const [s] of marks?.scenes ?? []) if (s > 0) pts.push({ at: s, kind: "scene" });
  for (const [s, e] of marks?.speechRanges ?? []) pts.push({ at: s, kind: "speech" }, { at: e, kind: "speech" });
  const toSource = (t: number) => clip.in + (t - start) * speedOf(clip);
  if (playhead !== null) pts.push({ at: toSource(playhead), kind: "playhead" });
  for (const t of music) pts.push({ at: toSource(t), kind: "music" });
  for (const t of bars) pts.push({ at: toSource(t), kind: "bar" });
  return pts.filter((p) => p.at >= 0 && (duration === null || p.at <= duration + 1e-6));
}

export const SNAP_NAMES: Record<SnapKind, string> = {
  playhead: "Playhead",
  scene: "Scene change",
  speech: "Speech edge",
  source: "End of the shot",
  music: "Song edge",
  bar: "Bar",
};

/** The `trim_clip` command for a trim, or null when nothing changed. */
export function trimCommand(
  clip: Pick<Clip, "id" | "in" | "out">,
  next: { in: number; out: number },
): { type: "trim_clip"; clip: string; in?: number; out?: number } | null {
  const cmd: { type: "trim_clip"; clip: string; in?: number; out?: number } = { type: "trim_clip", clip: clip.id };
  if (Math.abs(next.in - clip.in) > 1e-4) cmd.in = next.in;
  if (Math.abs(next.out - clip.out) > 1e-4) cmd.out = next.out;
  return cmd.in === undefined && cmd.out === undefined ? null : cmd;
}

// What changed

const sameCrop = (a: Crop, b: Crop) => a.x === b.x && a.y === b.y && a.w === b.w && a.h === b.h;

/** Indices (into `seq`) of a longest increasing run, found in O(n log n). */
function longestRising(seq: readonly number[]): Set<number> {
  const tails: number[] = [];
  const prev: number[] = new Array(seq.length).fill(-1);
  for (let i = 0; i < seq.length; i++) {
    let lo = 0;
    let hi = tails.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (seq[tails[mid]] < seq[i]) lo = mid + 1;
      else hi = mid;
    }
    if (lo > 0) prev[i] = tails[lo - 1];
    tails[lo] = i;
  }
  const keep = new Set<number>();
  for (let i = tails.length ? tails[tails.length - 1] : -1; i >= 0; i = prev[i]) keep.add(i);
  return keep;
}

/**
 * Clips and songs that `next` added, trimmed, reframed or moved compared with `prev`.
 * A reorder flags only the clips that moved, not the ones that shifted to make room.
 */
export function changedIds(prev: Timeline | null, next: Timeline): string[] {
  const out: string[] = [];
  const before = new Map((prev?.sequence ?? []).map((c, i) => [c.id, { c, i }]));
  const kept: { id: string; i: number }[] = [];
  for (const c of next.sequence) {
    const old = before.get(c.id);
    if (
      !old ||
      old.c.in !== c.in ||
      old.c.out !== c.out ||
      speedOf(old.c) !== speedOf(c) ||
      old.c.source !== c.source ||
      !sameCrop(old.c.crop, c.crop)
    ) {
      out.push(c.id);
    }
    if (old) kept.push({ id: c.id, i: old.i });
  }
  const still = longestRising(kept.map((k) => k.i));
  kept.forEach((k, n) => {
    if (!still.has(n) && !out.includes(k.id)) out.push(k.id);
  });

  const songs = new Map<string, string>();
  for (const tr of prev?.audio.soundtracks ?? []) {
    for (const it of tr.items) songs.set(it.id, `${tr.id}|${it.source}|${it.start}|${it.in}|${it.out}|${it.fadeIn}|${it.fadeOut}`);
  }
  for (const tr of next.audio.soundtracks) {
    for (const it of tr.items) {
      if (songs.get(it.id) !== `${tr.id}|${it.source}|${it.start}|${it.in}|${it.out}|${it.fadeIn}|${it.fadeOut}`) out.push(it.id);
    }
  }
  return out;
}

// Zoom

const TICK_STEPS = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600];

/** Seconds between ruler labels, so labels sit at least `minPx` apart. */
export function tickStep(pps: number, minPx = 56): number {
  return TICK_STEPS.find((s) => s * pps >= minPx) ?? TICK_STEPS[TICK_STEPS.length - 1];
}
