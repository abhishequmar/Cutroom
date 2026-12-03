/**
 * Editing songs on the soundtracks: placing one at the playhead, dragging it in time or
 * onto another soundtrack, trimming its edges, and the commands each sends. Pure, so it
 * is tested without a browser.
 *
 * Songs are placed by time and may not overlap on one soundtrack. Trimming the start of
 * a song moves its start with it, so the music under the rest of the song stays put.
 */

import { roundToFrame } from "./edit";
import { itemEnd } from "./mix";
import { clipLength } from "./speed";
import type { MusicItem, Soundtrack, Timeline } from "./types";

export const MAX_SOUNDTRACKS = 4;
/** Shortest song a trim can leave, seconds. */
export const MIN_SONG = 0.5;

/** The next free ID like `m3`, as the server picks it: one past the highest in use. */
export function nextId(t: Timeline, prefix: string): string {
  const ids = [
    ...t.sequence.map((c) => c.id),
    ...t.audio.soundtracks.flatMap((tr) => [tr.id, ...tr.items.map((i) => i.id)]),
  ];
  const re = new RegExp(`^${prefix}(\\d+)$`);
  let high = 0;
  for (const id of ids) {
    const m = re.exec(id);
    if (m) high = Math.max(high, Number(m[1]));
  }
  return `${prefix}${high + 1}`;
}

type Span = Pick<MusicItem, "id" | "start" | "in" | "out">;

/** The song on `items` that [start, end) would overlap, ignoring `ignore`. */
export function overlapping<T extends Span>(items: readonly T[], start: number, end: number, ignore?: string): T | null {
  for (const it of items) {
    if (it.id === ignore) continue;
    if (start < itemEnd(it) - 1e-6 && it.start < end - 1e-6) return it;
  }
  return null;
}

/** The first start at or after `start` where `length` seconds fit between the songs already there. */
export function freeStart(items: readonly Span[], start: number, length: number, ignore?: string): number {
  let s = Math.max(0, start);
  const sorted = [...items].filter((i) => i.id !== ignore).sort((a, b) => a.start - b.start);
  for (const it of sorted) {
    if (s < itemEnd(it) - 1e-6 && it.start < s + length - 1e-6) s = itemEnd(it);
  }
  return s;
}

const r3 = (x: number) => Math.round(x * 1000) / 1000;

/**
 * Commands that place `source` on soundtrack `track` at `at` (moved later if a song is in
 * the way). With no soundtrack given, a new one is added in the same edit.
 */
export function placeCommands(
  t: Timeline,
  source: string,
  length: number,
  track: string | null,
  at: number,
): { commands: object[]; track: string; start: number } | null {
  const target = track ? t.audio.soundtracks.find((tr) => tr.id === track) : undefined;
  if (track && !target) return null;
  if (!target && t.audio.soundtracks.length >= MAX_SOUNDTRACKS) return null;
  const id = target?.id ?? nextId(t, "m");
  const start = r3(freeStart(target?.items ?? [], roundToFrame(at, t.format.fps), length));
  const place = { type: "place_music", source, track: id, start };
  return { commands: target ? [place] : [{ type: "add_soundtrack" }, place], track: id, start };
}

// Snapping

export type MusicSnapKind = "playhead" | "cut" | "song" | "bar";

export interface MusicSnap {
  /** Timeline seconds. */
  at: number;
  kind: MusicSnapKind;
}

export const MUSIC_SNAP_NAMES: Record<MusicSnapKind, string> = {
  playhead: "Playhead",
  cut: "Cut",
  song: "Song edge",
  bar: "Bar",
};

/** Timeline points a song can snap to: cuts (and the end of the video), the playhead, and other songs' edges. */
export function musicSnapPoints(t: Timeline, ignore: string, playhead: number | null): MusicSnap[] {
  const pts: MusicSnap[] = [];
  let at = 0;
  pts.push({ at: 0, kind: "cut" });
  for (const c of t.sequence) {
    at += clipLength(c);
    pts.push({ at, kind: "cut" });
  }
  if (playhead !== null) pts.push({ at: playhead, kind: "playhead" });
  for (const tr of t.audio.soundtracks) {
    for (const it of tr.items) {
      if (it.id === ignore) continue;
      pts.push({ at: it.start, kind: "song" }, { at: itemEnd(it), kind: "song" });
    }
  }
  return pts;
}

/** Bars of a song that fall inside its in/out, as timeline seconds. */
export function barsOnTimeline(item: Pick<MusicItem, "start" | "in" | "out">, bars: readonly number[]): number[] {
  return bars.filter((b) => b >= item.in - 1e-6 && b <= item.out + 1e-6).map((b) => item.start + b - item.in);
}

// Moving

export interface MoveResult {
  start: number;
  snap: MusicSnap | null;
  /** The song in the way on the target soundtrack, if any. */
  blocked: MusicItem | null;
}

/**
 * Drag `item` by `delta` seconds onto `target`. Either its start or its end snaps to the
 * nearest point within `tolerance`; otherwise its start lands on a whole frame.
 */
export function moveSong(
  item: MusicItem,
  target: Soundtrack,
  delta: number,
  points: readonly MusicSnap[],
  tolerance: number,
  fps: number,
): MoveResult {
  const len = item.out - item.in;
  const raw = Math.max(0, item.start + delta);
  let snap: MusicSnap | null = null;
  let start = roundToFrame(raw, fps);
  let best = tolerance;
  for (const p of points) {
    for (const s of [p.at, p.at - len]) {
      const d = Math.abs(s - raw);
      if (s >= -1e-6 && d <= best) {
        best = d;
        snap = p;
        start = s;
      }
    }
  }
  start = r3(Math.max(0, start));
  return { start, snap, blocked: overlapping(target.items, start, start + len, item.id) };
}

// Trimming

export type SongEdge = "in" | "out";

export interface SongTrim {
  start: number;
  in: number;
  out: number;
  snap: MusicSnap | null;
  /** Stopped at the end of the song, a neighbour, or the shortest song allowed. */
  limited: boolean;
}

/**
 * Drag one edge of a song by `delta` seconds. The start edge moves the song's start and
 * in-point together; the end edge moves its out-point. Edges stop at the ends of the song
 * file, at the songs either side on the same soundtrack, and leave at least `MIN_SONG`.
 * They snap to timeline points and to the song's own bars (`bars`, song seconds).
 */
export function trimSong(
  item: MusicItem,
  edge: SongEdge,
  delta: number,
  opts: {
    duration: number | null;
    neighbours: readonly Span[];
    points: readonly MusicSnap[];
    bars: readonly number[];
    tolerance: number;
    fps: number;
  },
): SongTrim {
  const len = item.out - item.in;
  const end = item.start + len;
  // Timeline position of the dragged edge, and its allowed range.
  const edgeAt = edge === "in" ? item.start : end;
  let lo: number;
  let hi: number;
  if (edge === "in") {
    const prevEnd = Math.max(0, ...opts.neighbours.filter((n) => n.id !== item.id && itemEnd(n) <= item.start + 1e-6).map(itemEnd));
    lo = Math.max(item.start - item.in, prevEnd);
    hi = end - MIN_SONG;
  } else {
    const nextStart = Math.min(
      Infinity,
      ...opts.neighbours.filter((n) => n.id !== item.id && n.start >= end - 1e-6).map((n) => n.start),
    );
    lo = item.start + MIN_SONG;
    hi = Math.min(opts.duration !== null ? item.start + opts.duration - item.in : Math.max(end, lo), nextStart);
  }
  const raw = edgeAt + delta;
  const cands: MusicSnap[] = [
    ...opts.points,
    // A bar of this song lands where the song plays it: its start plus how far past the in-point it is.
    ...opts.bars.map((b) => ({ at: item.start + b - item.in, kind: "bar" as const })),
  ];
  let snap: MusicSnap | null = null;
  if (opts.tolerance > 0) {
    let best = opts.tolerance;
    for (const p of cands) {
      const d = Math.abs(p.at - raw);
      if (d <= best && p.at >= lo - 1e-6 && p.at <= hi + 1e-6) {
        best = d;
        snap = p;
      }
    }
  }
  let at = snap ? snap.at : roundToFrame(raw, opts.fps);
  const limited = at < lo - 1e-9 || at > hi + 1e-9;
  at = Math.min(Math.max(at, lo), hi);
  if (limited) snap = null;
  const d = at - edgeAt;
  return edge === "in"
    ? { start: r3(item.start + d), in: r3(item.in + d), out: item.out, snap, limited }
    : { start: item.start, in: item.in, out: r3(item.out + d), snap, limited };
}

/**
 * Commands for a trimmed song: `trim_music` (with fades shortened if the song got shorter
 * than them) and, when the start edge moved, `move_music`. They run in an order that never
 * overlaps a neighbour in between, as one edit.
 */
export function trimCommands(item: MusicItem, next: Pick<SongTrim, "start" | "in" | "out">): object[] {
  const trim: Record<string, unknown> = { type: "trim_music", item: item.id };
  if (Math.abs(next.in - item.in) > 1e-4) trim.in = next.in;
  if (Math.abs(next.out - item.out) > 1e-4) trim.out = next.out;
  const len = next.out - next.in;
  const fades = item.fadeIn + item.fadeOut;
  if (fades > len) {
    const k = len / fades;
    trim.fadeIn = Math.floor(item.fadeIn * k * 1000) / 1000;
    trim.fadeOut = Math.floor(item.fadeOut * k * 1000) / 1000;
  }
  const moved = Math.abs(next.start - item.start) > 1e-4;
  if (Object.keys(trim).length === 2) return moved ? [{ type: "move_music", item: item.id, start: next.start }] : [];
  if (!moved) return [trim];
  const move = { type: "move_music", item: item.id, start: next.start };
  // Growing to the left: move first (the song gets no longer); shrinking: trim first.
  return next.start < item.start ? [move, trim] : [trim, move];
}

/** The soundtracks with one song changed or moved, for drawing an edit before the server confirms it. */
export function withSong(
  tracks: readonly Soundtrack[],
  id: string,
  change: Partial<MusicItem>,
  toTrack?: string,
): Soundtrack[] {
  let moved: MusicItem | null = null;
  const out = tracks.map((tr) => {
    const found = tr.items.find((i) => i.id === id);
    if (!found) return tr;
    const next = { ...found, ...change };
    if (toTrack && toTrack !== tr.id) {
      moved = next;
      return { ...tr, items: tr.items.filter((i) => i.id !== id) };
    }
    return { ...tr, items: tr.items.map((i) => (i.id === id ? next : i)) };
  });
  if (!moved) return out;
  return out.map((tr) => (tr.id === toTrack ? { ...tr, items: [...tr.items, moved!].sort((a, b) => a.start - b.start) } : tr));
}
