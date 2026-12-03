/**
 * The music half of the preview mix.
 *
 * Each song near the playhead gets its own `<audio>` element streaming the song's
 * prepared `audio.m4a` (nothing is decoded whole, which matters on 8 GB), routed
 * element → gain → output on the player's AudioContext. Every frame the player calls
 * `update` with the master-clock time: songs under the playhead play and are nudged
 * back onto the clock the way the videos are, the next ones wait cued up, and each
 * gain is set from the mix (`mix.ts`): fades × soundtrack volume × ducking.
 *
 * The mix comes from `desk.audio`, so a slider you are dragging, a mute in flight or
 * Claude's change is heard on the next frame.
 */

import { desk } from "../desk.svelte";
import { live } from "../live.svelte";
import { marks } from "../marks.svelte";
import { clipAudible, duckDepth, fadeGain, itemsNear, songTime, speechOnTimeline, trackGain, type Range } from "../mix";
import { clipLength } from "../speed";
import type { Timeline } from "../types";
import { correction } from "./segments";

/** Cue songs this far ahead of their start. */
const LOOKAHEAD = 3;
/** Start a song playing (silent) this long before its start, so it is flowing at the cut. */
const PREROLL = 0.2;
const HAVE_FUTURE_DATA = 3;

class Voice {
  url: string | null = null;
  correcting = false;
  /** Song time to seek to once metadata arrives. */
  pending: number | null = null;
  node: MediaElementAudioSourceNode | null = null;
  gain: GainNode | null = null;
  readonly el: HTMLAudioElement;

  constructor(ctx: AudioContext | null, out: AudioNode | null) {
    this.el = new Audio();
    this.el.preload = "auto";
    this.el.addEventListener("loadedmetadata", () => {
      if (this.pending === null) return;
      this.el.currentTime = this.pending;
      this.pending = null;
    });
    if (ctx && out) {
      try {
        this.node = ctx.createMediaElementSource(this.el);
        this.gain = ctx.createGain();
        this.gain.gain.value = 0;
        this.node.connect(this.gain);
        this.gain.connect(out);
      } catch {
        this.node = null;
        this.gain = null;
      }
    }
  }

  load(url: string, at: number): void {
    this.url = url;
    this.pending = at;
    this.el.src = url;
  }

  seek(at: number): void {
    if (this.el.readyState === 0) this.pending = at;
    else if (Math.abs(this.el.currentTime - at) > 0.001) this.el.currentTime = at;
  }

  level(g: number, ctx: AudioContext | null): void {
    if (this.gain && ctx) this.gain.gain.setTargetAtTime(g, ctx.currentTime, 0.015);
    else this.el.volume = Math.min(1, Math.max(0, g));
  }

  dispose(): void {
    this.el.pause();
    this.el.removeAttribute("src");
    this.el.load();
    this.node?.disconnect();
    this.gain?.disconnect();
  }
}

export interface MusicStats {
  voices: number;
  playing: number;
  /** Largest drift of a playing song from the clock, seconds. */
  drift: number;
  seeks: number;
  /** Gain each song is set to (fade × volume × ducking), by music item ID. */
  levels: Record<string, number>;
  /** Ducking depth at the playhead, 0–1. */
  duck: number;
}

export class Mixer {
  stats: MusicStats = { voices: 0, playing: 0, drift: 0, seeks: 0, levels: {}, duck: 0 };

  #ctx: AudioContext | null = null;
  #out: GainNode | null = null;
  #voices = new Map<string, Voice>();
  #speechKey: unknown[] = [];
  #speech: Range[] = [];

  /** Join the player's AudioContext. Voices made before this are remade on it. */
  attach(ctx: AudioContext): void {
    if (this.#ctx === ctx) return;
    this.#ctx = ctx;
    try {
      this.#out = ctx.createGain();
      this.#out.connect(ctx.destination);
    } catch {
      this.#out = null;
    }
    this.clear();
  }

  /** Where people speak on the timeline, recomputed when the timeline or the analyses change. */
  speech(t: Timeline | null): Range[] {
    const project = live.project;
    const key = [t?.sequence, marks.byKey, project];
    if (key.some((k, i) => k !== this.#speechKey[i])) {
      this.#speechKey = key;
      this.#speech = speechOnTimeline(t, (src) => marks.get(project, src)?.speechRanges ?? null);
    }
    return this.#speech;
  }

  /**
   * Bring the songs in line with timeline time `t`. While `running`, songs under the
   * playhead play on the clock; otherwise (paused, or the video is loading) they wait.
   */
  update(t: number, running: boolean): void {
    const tl = live.timeline;
    const audio = desk.audio;
    if (!tl || !audio) {
      this.clear();
      return;
    }
    const view: Timeline = { ...tl, audio };
    let videoEnd = 0;
    for (const c of tl.sequence) videoEnd += clipLength(c);
    const speaking = clipAudible(audio.clipAudio);
    const depth = speaking ? duckDepth(this.speech(tl), t) : 0;

    const levels: Record<string, number> = {};
    const wanted = new Set<string>();
    let playing = 0;
    let drift = 0;
    for (const { track, item } of itemsNear(view, t, LOOKAHEAD)) {
      const url = live.media[item.source]?.files.audio;
      if (!url) continue;
      wanted.add(item.id);
      let v = this.#voices.get(item.id);
      if (!v) {
        v = new Voice(this.#ctx, this.#out);
        this.#voices.set(item.id, v);
      }
      const at = songTime(item, t);
      const cue = Math.max(0, item.in - PREROLL);
      if (v.url !== url) v.load(url, Math.max(cue, at));

      const gain = fadeGain(item, t, videoEnd) * trackGain(track, depth, speaking);
      v.level(gain, this.#ctx);
      levels[item.id] = Math.round(gain * 1000) / 1000;

      if (running && t >= item.start - PREROLL && at >= 0) {
        playing++;
        drift = Math.max(drift, Math.abs(this.#follow(v, at)));
      } else {
        if (!v.el.paused) v.el.pause();
        // Wait at the song's in-point (or where the playhead is inside it).
        const want = t < item.start ? cue : at;
        if (!v.el.seeking && Math.abs(v.el.currentTime - want) > 0.05) v.seek(want);
      }
    }
    for (const [id, v] of this.#voices) {
      if (!wanted.has(id)) {
        v.dispose();
        this.#voices.delete(id);
      }
    }
    this.stats.voices = this.#voices.size;
    this.stats.playing = playing;
    this.stats.drift = drift;
    this.stats.levels = levels;
    this.stats.duck = depth;
  }

  /** Keep a playing song on the clock: nudge its rate, or seek if it is far off. Returns its drift. */
  #follow(v: Voice, want: number): number {
    const el = v.el;
    if (el.paused) void el.play().catch(() => {});
    if (el.seeking || el.readyState < HAVE_FUTURE_DATA) return 0;
    const drift = el.currentTime - want;
    const rate = correction(drift, v.correcting ? 0.015 : 0.04);
    v.correcting = rate !== 1;
    if (rate === null) {
      v.seek(want + 0.03);
      el.playbackRate = 1;
      this.stats.seeks++;
    } else if (Math.abs(el.playbackRate - rate) > 0.004) {
      el.playbackRate = rate;
    }
    return drift;
  }

  /** Stop every song where it is (pause). */
  pause(): void {
    for (const v of this.#voices.values()) {
      v.el.pause();
      v.el.playbackRate = 1;
    }
  }

  clear(): void {
    for (const v of this.#voices.values()) v.dispose();
    this.#voices.clear();
  }
}
