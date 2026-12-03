/**
 * Timeline playback on two video elements.
 *
 * One element (the active one) shows the clip under the playhead; the other is
 * loaded and paused on the first frame of the next clip. At the cut they swap,
 * so the next picture is already decoded and the change has no gap. The master
 * clock (`clock.ts`) drives time; each frame the active video is nudged back onto
 * it with a small playback-rate change, or a seek if it is far off.
 *
 * Clip audio comes from the video elements, routed through the AudioContext so
 * the clip-audio volume and mute apply live. Music joins the same context through
 * the mixer (`mixer.ts`), which follows the same clock.
 */

import { desk } from "../desk.svelte";
import { live } from "../live.svelte";
import { Clock } from "./clock";
import { Mixer, type MusicStats } from "./mixer";
import { correction, indexAt, segments, sourceTime, timelineTime, total, type Segment } from "./segments";

/**
 * One video element and what it is set up to show. A class rather than an object
 * literal: Rollup's tree-shaking once treated `pending` on a literal as always null
 * and deleted the seek that applies it.
 */
class Slot {
  /** Clip ID this element is set up for. */
  seg: string | null = null;
  url: string | null = null;
  /** Source time to seek to once metadata arrives. */
  pending: number | null = null;
  gain: GainNode | null = null;
  /** Speed of the clip this element shows: its normal playback rate. */
  speed = 1;
  /** Whether this element is heard, as last applied (null: apply on the next check). */
  heard: boolean | null = null;
  /** Correcting drift: keep going until it is nearly gone, so the rate doesn't flutter at the edge. */
  correcting = false;

  constructor(readonly el: HTMLVideoElement) {
    el.addEventListener("loadedmetadata", () => this.applyPending());
  }

  applyPending(): void {
    if (this.pending === null) return;
    this.el.currentTime = this.pending;
    this.pending = null;
  }
}

const HAVE_FUTURE_DATA = 3;
/**
 * The next clip starts playing (hidden and silent) this many seconds before its cut,
 * from that far before its in-point, so at the swap it is already presenting frames.
 * Without it, play() takes a frame or two to start and the cut holds a frame.
 */
const PREROLL = 0.25;

export interface Stats {
  /** Video time minus clock time on the active element, seconds. */
  drift: number;
  rate: number;
  seeks: number;
  swaps: number;
  /** Frames where the active element couldn't show the clip under the playhead. */
  stalls: number;
  /** Recent hard seeks: [timeline seconds, drift]. */
  seekLog: [number, number][];
  music: MusicStats;
}

class Player {
  playing = $state(false);
  /** Timeline seconds at the playhead. */
  time = $state(0);
  /** Which of the two elements is on screen. */
  shown = $state(0);
  /** The clip under the playhead has no proxy yet. */
  noProxy = $state(false);
  /** Playing, but the video is still loading. */
  waiting = $state(false);

  #mixer = new Mixer();
  stats: Stats = { drift: 0, rate: 1, seeks: 0, swaps: 0, stalls: 0, seekLog: [], music: this.#mixer.stats };

  #clock = new Clock();
  #slots: Slot[] = [];
  #active = 0;
  #raf = 0;
  #master: GainNode | null = null;
  #starting = false;

  get segments(): Segment[] {
    return segments(live.timeline);
  }

  get duration(): number {
    return total(this.segments);
  }

  /** Called by the viewer when its two video elements mount. */
  attach(a: HTMLVideoElement, b: HTMLVideoElement): () => void {
    this.#slots = [new Slot(a), new Slot(b)];
    this.#active = 0;
    this.shown = 0;
    this.sync();
    return () => {
      this.pause();
      for (const s of this.#slots) {
        s.el.removeAttribute("src");
        s.el.load();
      }
      this.#slots = [];
      this.#mixer.clear();
    };
  }

  // Transport

  async play(): Promise<void> {
    if (this.playing || this.#starting || this.#slots.length === 0) return;
    const segs = this.segments;
    if (segs.length === 0) return;
    if (this.time >= total(segs) - 0.01) this.seek(0);
    this.#starting = true;
    try {
      await this.#wakeAudio();
      // Start the video first and pin the clock to where it actually is once frames flow,
      // so the first second isn't spent catching up.
      const seg = segs[indexAt(segs, this.time)];
      const el = this.#slots[this.#active]?.el;
      if (seg && el && this.#slots[this.#active].seg === seg.id && el.readyState >= 2) {
        await Promise.race([el.play().catch(() => {}), new Promise((r) => setTimeout(r, 400))]);
        if (!el.paused && !el.seeking) this.time = Math.min(Math.max(seg.start, timelineTime(seg, el.currentTime)), seg.end);
      }
    } finally {
      this.#starting = false;
    }
    this.playing = true;
    this.#clock.set(this.time, 1);
    this.#tick();
  }

  pause(): void {
    if (!this.playing) return;
    this.time = Math.min(this.#clock.now(), this.duration);
    this.playing = false;
    this.#clock.set(this.time, 0);
    cancelAnimationFrame(this.#raf);
    for (const s of this.#slots) {
      s.el.pause();
      s.el.playbackRate = 1;
    }
    this.#mixer.pause();
    this.sync();
  }

  toggle(): void {
    if (this.playing) this.pause();
    else void this.play();
  }

  seek(t: number): void {
    const end = this.duration;
    this.time = Math.min(Math.max(0, t), end);
    this.#clock.set(this.time, this.playing ? 1 : 0);
    this.#place(this.time, true);
    this.#mixer.update(this.time, this.playing);
  }

  /** Step by whole frames at the sequence frame rate. */
  step(frames: number): void {
    const fps = live.timeline?.format.fps ?? 25;
    if (this.playing) this.pause();
    this.seek(Math.round(this.time * fps + frames) / fps);
  }

  /** Re-place the picture after the timeline changed or the elements mounted. */
  sync(): void {
    const end = this.duration;
    if (this.time > end) this.time = end;
    if (!this.playing) {
      this.#place(this.time, true);
      // Cue the songs at the playhead, so play starts with them ready.
      this.#mixer.update(this.time, false);
    }
  }

  // Engine

  #tick = (): void => {
    if (!this.playing) return;
    const segs = this.segments;
    const end = total(segs);
    let t = this.#clock.now();

    const active = this.#slots[this.#active];
    const seg = segs[indexAt(segs, t)];
    // Hold the clock while the clip under the playhead is loading or seeking, instead of running ahead of it.
    if (seg && active?.seg === seg.id && active.url && (active.el.readyState < HAVE_FUTURE_DATA || active.el.seeking)) {
      this.waiting = true;
      this.stats.stalls++;
      this.#clock.set(this.time, 1);
      t = this.time;
    } else {
      this.waiting = false;
    }

    if (t >= end) {
      this.time = end;
      this.pause();
      return;
    }
    this.time = t;
    this.#place(t, false);
    this.applyMix();
    this.#mixer.update(t, !this.waiting);
    this.#raf = requestAnimationFrame(this.#tick);
  };

  /**
   * Show the clip under `t` on the active element and load the next one on the other.
   * `exact` seeks the active element straight to `t` (paused, or after a jump).
   */
  #place(t: number, exact: boolean): void {
    if (this.#slots.length < 2) return;
    const segs = this.segments;
    let i = indexAt(segs, t);
    // At the very end, hold the last frame of the last clip.
    if (i < 0 && segs.length && t >= total(segs)) i = segs.length - 1;
    const seg = segs[i];
    if (!seg) {
      this.noProxy = false;
      for (const s of this.#slots) this.#load(s, null, 0);
      return;
    }

    // At a cut, the standby element already holds this clip: swap.
    let active = this.#slots[this.#active];
    if (active.seg !== seg.id) {
      const other = this.#slots[1 - this.#active];
      if (other.seg === seg.id && other.url === this.#proxy(seg.source)) {
        active.el.pause();
        this.#active = 1 - this.#active;
        active = other;
        this.stats.swaps++;
        this.#audible();
      } else {
        exact = true;
      }
    }
    this.shown = this.#active;

    const url = this.#proxy(seg.source);
    this.noProxy = url === null;
    const want = sourceTime(seg, t);
    if (active.seg !== seg.id || active.url !== url) {
      this.#load(active, seg, want, url);
    } else if (exact) {
      this.#seekTo(active, want);
    }

    active.speed = seg.speed;

    // Get the next clip ready on the other element, a preroll before its in-point.
    const standby = this.#slots[1 - this.#active];
    const next = segs[i + 1];
    let prerolling = false;
    if (next) {
      const nextUrl = this.#proxy(next.source);
      standby.speed = next.speed;
      if (standby.seg !== next.id || standby.url !== nextUrl) {
        this.#load(standby, next, Math.max(0, next.in - PREROLL * next.speed), nextUrl);
      } else if (this.playing && nextUrl) {
        // Run it alongside the clock once the cut is near (and there is footage before its in-point).
        const remaining = next.start - t;
        const at = next.in - remaining * next.speed;
        if (remaining <= PREROLL && at >= 0) {
          prerolling = true;
          this.#follow(standby, at, false);
        }
      }
    }
    if (!prerolling && !standby.el.paused) standby.el.pause();
    this.#audible();

    if (!url) return;
    if (this.playing) {
      if (!exact) this.#follow(active, want, true);
      else if (active.el.paused) {
        active.el.playbackRate = active.speed;
        void active.el.play().catch(() => {});
      }
    } else if (!active.el.paused) {
      active.el.pause();
    }
  }

  /**
   * Keep a playing element on the clock: nudge its rate, or seek if it is far off.
   * The element's normal rate is its clip's speed; drift is measured in timeline seconds.
   */
  #follow(slot: Slot, want: number, isActive: boolean): void {
    const el = slot.el;
    const speed = slot.speed;
    if (el.paused) {
      el.playbackRate = speed;
      void el.play().catch(() => {});
    }
    if (el.seeking || el.readyState < HAVE_FUTURE_DATA) return;
    const drift = (el.currentTime - want) / speed;
    // Start correcting past about a frame (35 ms), stop once within 10 ms.
    const nudge = correction(drift, slot.correcting ? 0.01 : 0.035);
    slot.correcting = nudge !== 1;
    if (nudge === null) {
      this.#seekTo(slot, want + 0.05 * speed);
      el.playbackRate = speed;
      if (isActive) {
        this.stats.seeks++;
        this.stats.seekLog = [...this.stats.seekLog.slice(-19), [this.time, drift]];
      }
    } else if (Math.abs(el.playbackRate - nudge * speed) > 0.004 * speed) {
      el.playbackRate = nudge * speed;
    }
    if (isActive) {
      this.stats.drift = drift;
      this.stats.rate = el.playbackRate;
    }
  }

  #load(slot: Slot, seg: Segment | null, at: number, url: string | null = null): void {
    slot.seg = seg?.id ?? null;
    if (slot.url !== url) {
      slot.url = url;
      slot.el.pause();
      slot.el.playbackRate = 1;
      if (url) {
        slot.pending = at;
        slot.el.src = url;
      } else {
        slot.pending = null;
        slot.el.removeAttribute("src");
        slot.el.load();
      }
      return;
    }
    if (url) this.#seekTo(slot, at);
  }

  #seekTo(slot: Slot, at: number): void {
    if (slot.el.readyState === 0) slot.pending = at;
    else if (Math.abs(slot.el.currentTime - at) > 0.001) slot.el.currentTime = at;
  }

  #proxy(source: string): string | null {
    return live.media[source]?.files.proxy ?? null;
  }

  // Audio

  async #wakeAudio(): Promise<void> {
    const ctx = await this.#clock.wake();
    if (ctx) this.#mixer.attach(ctx);
    if (!ctx || this.#master) return;
    try {
      this.#master = ctx.createGain();
      this.#master.connect(ctx.destination);
      for (const s of this.#slots) {
        s.gain = ctx.createGain();
        ctx.createMediaElementSource(s.el).connect(s.gain);
        s.gain.connect(this.#master);
      }
      this.applyMix();
    } catch {
      // Without the graph the elements still play their sound directly.
      this.#master = null;
      for (const sl of this.#slots) sl.gain = null;
    }
    for (const s of this.#slots) s.heard = null;
    this.#audible();
  }

  /**
   * Only the element on screen is heard; the standby may be prerolling. A clip at
   * another speed is silent, as in the export.
   */
  #audible(): void {
    const ctx = this.#clock.context;
    this.#slots.forEach((s, i) => {
      const on = i === this.#active && Math.abs(s.speed - 1) <= 1e-6;
      if (s.heard === on) return;
      s.heard = on;
      if (s.gain && ctx) {
        s.el.muted = false;
        s.gain.gain.setTargetAtTime(on ? 1 : 0, ctx.currentTime, 0.003);
      } else s.el.muted = !on;
    });
  }

  /** Clip-audio volume and mute, as the desk has them (a slider you are dragging included). */
  applyMix(): void {
    const mix = desk.audio?.clipAudio;
    const level = !mix || mix.mute ? 0 : mix.volume;
    const ctx = this.#clock.context;
    if (this.#master && ctx) this.#master.gain.setTargetAtTime(level, ctx.currentTime, 0.02);
    else for (const s of this.#slots) s.el.volume = level;
  }
}

export const player = new Player();
