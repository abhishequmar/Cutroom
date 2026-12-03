/**
 * The preview mix as numbers: how loud each song is at a given moment. Pure, so it is
 * tested without a browser, and so the export (M12) can follow the same rules.
 *
 * - A song's level is its fades × its soundtrack's volume × ducking.
 * - Fades are linear. Music that runs past the end of the video also fades out over
 *   the last `PAST_END_FADE` seconds of the video, as the export will.
 * - Ducking lowers a soundtrack by `amountDb` while someone in the clip audio speaks.
 *   Speech comes from each source's analysis (speech ranges), or the whole clip when
 *   only its `speech` flag is known. Gaps shorter than `DUCK_BRIDGE` stay ducked; the
 *   dip starts `DUCK_ATTACK` before the words and comes back over `DUCK_RELEASE`.
 *   Nothing ducks while the clip audio is muted or at 0, since no one is heard.
 */

import { clipLength, retimed } from "./speed";
import type { MusicItem, Soundtrack, Timeline, TrackMix } from "./types";

export const PAST_END_FADE = 2;
export const DUCK_ATTACK = 0.2;
export const DUCK_RELEASE = 0.6;
export const DUCK_BRIDGE = 1.0;

/** [start, end] in timeline seconds. */
export type Range = [number, number];

const clamp01 = (x: number) => Math.min(1, Math.max(0, x));

export function itemEnd(item: Pick<MusicItem, "start" | "in" | "out">): number {
  return item.start + item.out - item.in;
}

/** Seconds inside the song that timeline time `t` plays. */
export function songTime(item: Pick<MusicItem, "start" | "in">, t: number): number {
  return item.in + (t - item.start);
}

/** Fade level (0–1) of a song at timeline time `t`. `videoEnd` is where the video track ends. */
export function fadeGain(item: MusicItem, t: number, videoEnd: number): number {
  const len = item.out - item.in;
  const local = t - item.start;
  if (local < 0 || local > len) return 0;
  let g = 1;
  if (item.fadeIn > 0 && local < item.fadeIn) g *= local / item.fadeIn;
  if (item.fadeOut > 0 && local > len - item.fadeOut) g *= (len - local) / item.fadeOut;
  if (videoEnd > 0 && itemEnd(item) > videoEnd + 1e-3) {
    if (t >= videoEnd) return 0;
    const fade = Math.min(PAST_END_FADE, videoEnd);
    if (t > videoEnd - fade) g *= (videoEnd - t) / fade;
  }
  return clamp01(g);
}

/** Speech ranges of a source, in source seconds. */
export type SpeechOf = (source: string) => readonly (readonly [number, number])[] | null;

/**
 * Where someone speaks on the timeline: each clip's speech ranges mapped through its
 * in-point and start, or the whole clip when only its `speech` flag is known. Sorted,
 * with gaps shorter than `bridge` merged.
 */
export function speechOnTimeline(t: Timeline | null, speechOf: SpeechOf, bridge = DUCK_BRIDGE): Range[] {
  if (!t) return [];
  const raw: Range[] = [];
  let at = 0;
  for (const c of t.sequence) {
    const len = clipLength(c);
    const ranges = speechOf(c.source);
    if (retimed(c)) {
      // A clip at another speed plays without its sound, so no one is heard.
    } else if (ranges) {
      for (const [a, b] of ranges) {
        const s = Math.max(a, c.in);
        const e = Math.min(b, c.out);
        if (e > s) raw.push([at + s - c.in, at + e - c.in]);
      }
    } else if (c.speech) {
      raw.push([at, at + len]);
    }
    at += len;
  }
  raw.sort((x, y) => x[0] - y[0]);
  const out: Range[] = [];
  for (const r of raw) {
    const last = out[out.length - 1];
    if (last && r[0] - last[1] < bridge) last[1] = Math.max(last[1], r[1]);
    else out.push([r[0], r[1]]);
  }
  return out;
}

/** How far into its dip ducking is at `t`: 0 none, 1 the full amount. */
export function duckDepth(ranges: readonly Range[], t: number, attack = DUCK_ATTACK, release = DUCK_RELEASE): number {
  let d = 0;
  for (const [s, e] of ranges) {
    if (t < s - attack) break;
    if (t > e + release) continue;
    if (t < s) d = Math.max(d, attack > 0 ? (t - (s - attack)) / attack : 1);
    else if (t <= e) return 1;
    else d = Math.max(d, release > 0 ? 1 - (t - e) / release : 0);
  }
  return clamp01(d);
}

export const dbToGain = (db: number) => Math.pow(10, db / 20);

/** Clip audio can be heard, so ducking has something to make room for. */
export function clipAudible(clipAudio: TrackMix): boolean {
  return !clipAudio.mute && clipAudio.volume > 0;
}

/** A soundtrack's level at `t`: volume and mute, lowered by ducking under speech. */
export function trackGain(
  track: Pick<Soundtrack, "volume" | "mute" | "duck">,
  depth: number,
  clipAudioOn: boolean,
): number {
  if (track.mute) return 0;
  if (!track.duck.on || !clipAudioOn || depth <= 0) return track.volume;
  return track.volume * dbToGain(track.duck.amountDb * depth);
}

/** Songs that play at `t` or start within `ahead` seconds, on any soundtrack. */
export function itemsNear(t: Timeline | null, at: number, ahead: number): { track: Soundtrack; item: MusicItem }[] {
  const out: { track: Soundtrack; item: MusicItem }[] = [];
  for (const track of t?.audio.soundtracks ?? []) {
    for (const item of track.items) {
      if (at < itemEnd(item) && at >= item.start - ahead) out.push({ track, item });
    }
  }
  return out;
}

/** Parts of `ranges` that fall inside one song, relative to its start (for drawing duck stripes). */
export function rangesWithin(ranges: readonly Range[], item: Pick<MusicItem, "start" | "in" | "out">): Range[] {
  const s = item.start;
  const e = itemEnd(item);
  const out: Range[] = [];
  for (const [a, b] of ranges) {
    const x = Math.max(a, s);
    const y = Math.min(b, e);
    if (y > x) out.push([x - s, y - s]);
  }
  return out;
}
