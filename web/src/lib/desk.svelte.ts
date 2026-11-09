/**
 * The mixing desk: your volume, mute and ducking controls, and soundtrack edits on their
 * way to the server.
 *
 * `audio` is the mix as you hear and see it: the server's, with an edit in flight drawn
 * on top (until the version it was made on is replaced) and a slider you are still
 * dragging. The preview mixer reads it every frame, so changes are heard at once.
 */

import { claude } from "./claude.svelte";
import { live } from "./live.svelte";
import type { Soundtrack, Timeline } from "./types";

export type Audio = Timeline["audio"];
export const CLIP_AUDIO = "clipAudio";

class Desk {
  /** Volumes under a slider you are dragging, by track ID (or `clipAudio`). */
  draft = $state.raw<Record<string, number>>({});
  #pending = $state.raw<{ base: number; audio: Audio } | null>(null);

  /** An edit is in flight and hasn't come back yet. */
  waiting = $derived(!!this.#pending && this.#pending.base === live.timeline?.version);
  editable = $derived(!!live.timeline && !claude.locked && !this.waiting && live.connection === "live");

  audio = $derived.by<Audio | null>(() => {
    const t = live.timeline;
    if (!t) return null;
    const base = this.waiting ? this.#pending!.audio : t.audio;
    const d = this.draft;
    if (!Object.keys(d).length) return base;
    return {
      clipAudio: CLIP_AUDIO in d ? { ...base.clipAudio, volume: d[CLIP_AUDIO] } : base.clipAudio,
      soundtracks: base.soundtracks.map((tr) => (tr.id in d ? { ...tr, volume: d[tr.id] } : tr)),
    };
  });

  /** Send commands as one edit, drawing `preview` until the result arrives. */
  async send(commands: object[], preview?: Audio, label?: string): Promise<{ created: string[] } | null> {
    const t = live.timeline;
    if (!t || !commands.length) return null;
    if (preview) this.#pending = { base: t.version, audio: preview };
    const result = await live.commands(commands, label);
    if (result === null) this.#pending = null;
    return result;
  }

  #base(): Audio | null {
    return live.timeline ? (this.waiting ? this.#pending!.audio : live.timeline.audio) : null;
  }

  #withTrack(id: string, change: Partial<Soundtrack>): Audio | undefined {
    const a = this.#base();
    if (!a) return undefined;
    if (id === CLIP_AUDIO) return { ...a, clipAudio: { ...a.clipAudio, ...change } };
    return { ...a, soundtracks: a.soundtracks.map((tr) => (tr.id === id ? { ...tr, ...change } : tr)) };
  }

  #mixOf(id: string): { volume: number; mute: boolean } | undefined {
    const a = this.#base();
    return id === CLIP_AUDIO ? a?.clipAudio : a?.soundtracks.find((tr) => tr.id === id);
  }

  /** Move a volume slider: heard at once, sent when you let go (`commitVolume`). */
  dragVolume(id: string, volume: number): void {
    this.draft = { ...this.draft, [id]: Math.min(1, Math.max(0, volume)) };
  }

  commitVolume(id: string): void {
    if (!(id in this.draft)) return;
    const volume = Math.round(this.draft[id] * 100) / 100;
    const { [id]: _, ...rest } = this.draft;
    const before = this.#mixOf(id)?.volume;
    const preview = this.#withTrack(id, { volume });
    this.draft = rest;
    if (before === undefined || Math.abs(before - volume) < 0.005 || !this.editable) return;
    void this.send([{ type: "set_mix", track: id, volume }], preview);
  }

  toggleMute(id: string): void {
    const mix = this.#mixOf(id);
    if (!mix || !this.editable) return;
    void this.send([{ type: "set_mix", track: id, mute: !mix.mute }], this.#withTrack(id, { mute: !mix.mute }));
  }

  toggleDuck(id: string): void {
    const tr = this.#base()?.soundtracks.find((x) => x.id === id);
    if (!tr || !this.editable) return;
    const duck = { ...tr.duck, on: !tr.duck.on };
    void this.send([{ type: "set_ducking", track: id, on: duck.on }], this.#withTrack(id, { duck }));
  }

  setDuckAmount(id: string, amountDb: number): void {
    const tr = this.#base()?.soundtracks.find((x) => x.id === id);
    if (!tr || !this.editable || tr.duck.amountDb === amountDb) return;
    const duck = { on: true, amountDb };
    void this.send([{ type: "set_ducking", track: id, on: true, amountDb }], this.#withTrack(id, { duck }));
  }

  reset(): void {
    this.draft = {};
    this.#pending = null;
  }
}

export const desk = new Desk();
