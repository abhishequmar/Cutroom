/**
 * Clip speed. `in`/`out` are seconds of the source; a clip at speed 0.5 lasts twice
 * that long on the timeline. A clip not at 1× plays without its own sound (the export
 * does the same). Pure.
 */

import type { Clip } from "./types";

export type Timed = Pick<Clip, "in" | "out"> & { speed?: number };

export const MIN_SPEED = 0.1;
export const MAX_SPEED = 12;
/** The speeds the Inspector offers. */
export const SPEED_STEPS = [0.25, 0.5, 0.75, 1, 1.5, 2] as const;

/** Positions on the speed slider. The slider is logarithmic: equal steps multiply the speed. */
export const SLIDER_STEPS = 1000;
const SPAN = Math.log(MAX_SPEED / MIN_SPEED);
/** How close (in log terms) the slider has to come to a preset to land on it exactly. */
const SNAP = 0.02;

/** Slider position (0 to SLIDER_STEPS) for a speed. */
export function speedToSlider(speed: number): number {
  const s = Math.min(MAX_SPEED, Math.max(MIN_SPEED, speed));
  return Math.round((Math.log(s / MIN_SPEED) / SPAN) * SLIDER_STEPS);
}

/** Speed for a slider position, rounded to 0.01× and snapped to any of `snaps` close by. */
export function sliderToSpeed(pos: number, snaps: readonly number[] = SPEED_STEPS): number {
  const p = Math.min(SLIDER_STEPS, Math.max(0, pos));
  const raw = MIN_SPEED * Math.exp((p / SLIDER_STEPS) * SPAN);
  let best: number | null = null;
  for (const s of snaps) {
    const d = Math.abs(Math.log(raw / s));
    if (d <= SNAP && (best === null || d < Math.abs(Math.log(raw / best)))) best = s;
  }
  if (best !== null) return best;
  return Math.min(MAX_SPEED, Math.max(MIN_SPEED, Math.round(raw * 100) / 100));
}

export function speedOf(c: { speed?: number }): number {
  return c.speed && c.speed > 0 ? c.speed : 1;
}

/** Seconds the clip lasts on the timeline. */
export function clipLength(c: Timed): number {
  return (c.out - c.in) / speedOf(c);
}

/** Not at normal speed, so its own sound is left out. */
export function retimed(c: { speed?: number }): boolean {
  return Math.abs(speedOf(c) - 1) > 1e-6;
}

export function speedLabel(speed: number): string {
  return `${Number(speed.toFixed(3))}×`;
}

/**
 * The speed that shows every source frame once at the sequence rate (100 fps on a
 * 25 fps sequence: 0.25), or null when the source isn't faster than the sequence.
 */
export function smoothSlowMo(sourceFps: number | null | undefined, sequenceFps: number): number | null {
  if (!sourceFps || sourceFps < sequenceFps * 1.5) return null;
  const s = sequenceFps / sourceFps;
  return Math.max(MIN_SPEED, Math.round(s * 1000) / 1000);
}
