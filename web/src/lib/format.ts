/** Formatting helpers for times, sizes and resolutions. Pure, so they're easy to reason about. */

import { clipLength } from "./speed";
import type { MediaItem, Timeline } from "./types";

/** 83.4 → "1:23", 4.25 → "0:04". */
export function secs(t: number): string {
  const s = Math.max(0, Math.round(t));
  const m = Math.floor(s / 60);
  return `${m}:${String(s % 60).padStart(2, "0")}`;
}

/** 63.456 → "1:03.46", for trim points and lengths where whole seconds are too coarse. */
export function precise(t: number): string {
  const cs = Math.max(0, Math.round(t * 100));
  const m = Math.floor(cs / 6000);
  const s = (cs % 6000) / 100;
  return `${m}:${s.toFixed(2).padStart(5, "0")}`;
}

/** Timecode HH:MM:SS:FF at the sequence frame rate. */
export function timecode(t: number, fps = 25): string {
  const rate = Math.max(1, Math.round(fps));
  const frames = Math.max(0, Math.round(t * rate));
  const f = frames % rate;
  const total = Math.floor(frames / rate);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${pad(Math.floor(total / 3600))}:${pad(Math.floor(total / 60) % 60)}:${pad(total % 60)}:${pad(f)}`;
}

export function bytes(n: number): string {
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)} GB`;
  if (n >= 1e6) return `${Math.round(n / 1e6)} MB`;
  return `${Math.max(1, Math.round(n / 1e3))} KB`;
}

/** Upright size of a video, after rotation. */
export function displaySize(item: MediaItem): [number, number] | null {
  const i = item.info;
  if (!i || !i.width || !i.height) return null;
  return i.rotation % 180 ? [i.height, i.width] : [i.width, i.height];
}

/** "8K", "4K", "1080p"… from the longer and shorter sides. */
export function resLabel(item: MediaItem): string | null {
  const size = displaySize(item);
  if (!size) return null;
  const long = Math.max(...size);
  const short = Math.min(...size);
  if (long >= 7680) return "8K";
  if (long >= 5120) return "5K";
  if (long >= 3840) return "4K";
  if (long >= 2688) return "2.7K";
  return `${short}p`;
}

export function codecLabel(codec: string | null | undefined): string {
  if (!codec) return "";
  const names: Record<string, string> = { hevc: "H.265", h264: "H.264", prores: "ProRes", av1: "AV1", vp9: "VP9" };
  return names[codec] ?? codec.toUpperCase();
}

/** "14:05" for today, otherwise "Nov 6, 14:05". */
export function clockTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === new Date().toDateString()) return time;
  return `${d.toLocaleDateString([], { month: "short", day: "numeric" })}, ${time}`;
}

export function duration(t: Timeline): number {
  return t.sequence.reduce((sum, c) => sum + clipLength(c), 0);
}

export function musicEnd(t: Timeline): number {
  let end = 0;
  for (const track of t.audio.soundtracks) {
    for (const i of track.items) end = Math.max(end, i.start + i.out - i.in);
  }
  return end;
}

/** Timeline IDs (clips and songs) that use each media ID. */
export function usage(t: Timeline | null): Map<string, string[]> {
  const used = new Map<string, string[]>();
  if (!t) return used;
  const add = (source: string, id: string) => {
    const list = used.get(source);
    if (list) list.push(id);
    else used.set(source, [id]);
  };
  for (const c of t.sequence) add(c.source, c.id);
  for (const track of t.audio.soundtracks) for (const i of track.items) add(i.source, i.id);
  return used;
}

/** Media IDs sort by kind then number: v2 before v10. */
export function byMediaId(a: { id: string }, b: { id: string }): number {
  const na = Number(a.id.slice(1));
  const nb = Number(b.id.slice(1));
  return a.id[0] === b.id[0] && !Number.isNaN(na) && !Number.isNaN(nb) ? na - nb : a.id.localeCompare(b.id);
}
