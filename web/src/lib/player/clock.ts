/**
 * The master clock. While the AudioContext runs, time comes from its `currentTime`, so the
 * video and (from M11) music scheduled on the same context all follow one clock. If audio can't start, it falls back to `performance.now`.
 */

export class Clock {
  #ctx: AudioContext | null = null;
  #anchorBase = 0;
  #anchorT = 0;
  #rate = 0;

  get context(): AudioContext | null {
    return this.#ctx;
  }

  /** Create or wake the AudioContext. Call from a click or key press so the browser allows it. */
  async wake(): Promise<AudioContext | null> {
    try {
      if (!this.#ctx) this.#ctx = new AudioContext({ latencyHint: "playback" });
      if (this.#ctx.state !== "running") await this.#ctx.resume();
    } catch {
      /* no audio device: run on performance.now */
    }
    return this.#ctx;
  }

  // Chosen when the clock is set, so one run never mixes the two time sources.
  #audio = false;

  // ctx.currentTime moves in audio-block steps (a few ms); smooth it with performance.now
  // between steps, so the playhead and drift checks don't jitter.
  #lastCtx = -1;
  #lastPerf = 0;

  #base(): number {
    const ctx = this.#ctx;
    const perf = performance.now() / 1000;
    if (this.#audio && ctx) {
      const c = ctx.currentTime;
      if (c !== this.#lastCtx) {
        this.#lastCtx = c;
        this.#lastPerf = perf;
      }
      // Never run more than one block ahead of the audio clock.
      return c + Math.min(perf - this.#lastPerf, 0.05);
    }
    return perf;
  }

  /** Timeline seconds now. */
  now(): number {
    return this.#anchorT + (this.#base() - this.#anchorBase) * this.#rate;
  }

  /** Pin timeline time `t` to this instant, running at `rate` (1 playing, 0 stopped). */
  set(t: number, rate: number): void {
    this.#audio = this.#ctx?.state === "running";
    this.#anchorBase = this.#base();
    this.#anchorT = t;
    this.#rate = rate;
  }

  get running(): boolean {
    return this.#rate !== 0;
  }
}
