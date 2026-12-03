import { describe, expect, it } from "vitest";
import { trimEdge } from "./edit";
import { speechOnTimeline } from "./mix";
import { segments, sourceTime, timelineTime } from "./player/segments";
import { clipLength, MAX_SPEED, MIN_SPEED, SLIDER_STEPS, sliderToSpeed, smoothSlowMo, speedToSlider } from "./speed";
import type { Timeline } from "./types";

const crop = { x: 0, y: 0, w: 1, h: 1 };
const tl = (speeds: number[]): Timeline =>
  ({
    project: "p",
    version: 1,
    format: { aspect: "9:16", width: 2160, height: 3840, fps: 25, setBy: null },
    sequence: speeds.map((speed, i) => ({ id: `c${i + 1}`, source: `v${i + 1}`, in: 1, out: 3, crop, speed, speech: false, setBy: null })),
    audio: { clipAudio: { volume: 1, mute: false, setBy: null }, soundtracks: [] },
  }) as Timeline;

describe("clip speed", () => {
  it("stretches a clip on the timeline", () => {
    expect(clipLength({ in: 1, out: 3, speed: 0.25 })).toBe(8);
    expect(clipLength({ in: 1, out: 3 })).toBe(2);
  });

  it("maps timeline time through the speed and back", () => {
    const segs = segments(tl([1, 0.5]));
    expect(segs.map((s) => [s.start, s.end])).toEqual([
      [0, 2],
      [2, 6],
    ]);
    expect(sourceTime(segs[1], 4)).toBe(2); // 2 s into a 0.5× clip is 1 s into the source
    expect(timelineTime(segs[1], 2)).toBe(4);
  });

  it("trims by source seconds of drag × speed, on timeline frames", () => {
    const limits = { duration: 10, minLength: 0.2, fps: 25, tolerance: 0 };
    const r = trimEdge({ in: 1, out: 3, speed: 0.5 }, "out", 2, limits);
    expect(r.out).toBe(4); // dragging 2 s of timeline moves the end 1 s through the source
    expect(clipLength({ ...r, speed: 0.5 })).toBe(6);
  });

  it("leaves retimed clips out of the speech that ducks music", () => {
    const speech = speechOnTimeline(tl([1, 0.5, 1]), () => [[0, 10]], 0);
    expect(speech).toEqual([
      [0, 2],
      [6, 8],
    ]);
  });

  it("finds the smooth slow-motion speed for high-frame-rate shots", () => {
    expect(smoothSlowMo(100, 25)).toBe(0.25);
    expect(smoothSlowMo(50, 25)).toBe(0.5);
    expect(smoothSlowMo(29.97, 25)).toBeNull();
  });
});

describe("speed slider", () => {
  it("runs from the slowest to the fastest speed", () => {
    expect(sliderToSpeed(0, [])).toBe(MIN_SPEED);
    expect(sliderToSpeed(SLIDER_STEPS, [])).toBe(MAX_SPEED);
    expect(sliderToSpeed(-50, [])).toBe(MIN_SPEED);
    expect(sliderToSpeed(SLIDER_STEPS + 50, [])).toBe(MAX_SPEED);
  });

  it("goes there and back", () => {
    for (const s of [0.1, 0.33, 1, 1.7, 3, 4, 7.5, 12]) {
      expect(sliderToSpeed(speedToSlider(s), [])).toBeCloseTo(s, 1);
    }
    expect(speedToSlider(20)).toBe(SLIDER_STEPS);
  });

  it("lands on presets close by", () => {
    expect(sliderToSpeed(speedToSlider(1) + 3)).toBe(1);
    expect(sliderToSpeed(speedToSlider(2) - 3)).toBe(2);
    expect(sliderToSpeed(speedToSlider(0.333) + 2, [0.333])).toBe(0.333);
    expect(sliderToSpeed(speedToSlider(3))).toBeCloseTo(3, 1); // not a preset: left as it is
  });
});
