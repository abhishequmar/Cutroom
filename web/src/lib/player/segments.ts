/** Where each clip sits on the timeline, and which one plays at a given time. Pure. */

import { clipLength, speedOf } from "../speed";
import type { Timeline } from "../types";

export interface Segment {
  id: string;
  source: string;
  /** Seconds inside the source. */
  in: number;
  out: number;
  /** Seconds on the timeline. */
  start: number;
  end: number;
  /** Playback speed: source seconds per timeline second. */
  speed: number;
}

export function segments(t: Timeline | null): Segment[] {
  const out: Segment[] = [];
  if (!t) return out;
  let at = 0;
  for (const c of t.sequence) {
    const len = clipLength(c);
    out.push({ id: c.id, source: c.source, in: c.in, out: c.out, start: at, end: at + len, speed: speedOf(c) });
    at += len;
  }
  return out;
}

export function total(segs: Segment[]): number {
  return segs.length ? segs[segs.length - 1].end : 0;
}

/** Index of the clip playing at `t`, or -1 when `t` is at or past the end (or there are no clips). */
export function indexAt(segs: Segment[], t: number): number {
  let lo = 0;
  let hi = segs.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (t < segs[mid].start) hi = mid - 1;
    else if (t >= segs[mid].end) lo = mid + 1;
    else return mid;
  }
  return -1;
}

/** Seconds inside the source file that timeline time `t` shows. */
export function sourceTime(seg: Segment, t: number): number {
  return seg.in + Math.min(Math.max(t - seg.start, 0), seg.end - seg.start) * seg.speed;
}

/** Timeline time at which `seg` shows source time `s` (the inverse of `sourceTime`). */
export function timelineTime(seg: Segment, s: number): number {
  return seg.start + (s - seg.in) / seg.speed;
}

/** Cut points: every clip start plus the end. */
export function cuts(segs: Segment[]): number[] {
  return segs.length ? [...segs.map((s) => s.start), total(segs)] : [];
}

/**
 * Playback rate that pulls a video back onto the clock. `drift` is video time minus
 * clock time in seconds: ahead slows down, behind speeds up, so it closes in about a second.
 * Returns null when the gap is too large to chase and the video should seek instead.
 */
export function correction(drift: number, deadband = 0.02, hard = 0.3, maxAdjust = 0.1): number | null {
  const d = Math.abs(drift);
  if (d > hard) return null;
  if (d <= deadband) return 1;
  return 1 - Math.max(-maxAdjust, Math.min(maxAdjust, drift));
}
