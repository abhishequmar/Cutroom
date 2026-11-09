import { describe, expect, it } from "vitest";
import {
  FORMAT_SIZES,
  fullCrop,
  matchesShape,
  moveCrop,
  outputLayout,
  refit,
  resizeCrop,
  sharpness,
  frameLayout,
} from "./frame";

const UHD = [3840, 2160] as const;
const PHONE = [1080, 1920] as const;
const V = FORMAT_SIZES["9:16"];
const H = FORMAT_SIZES["16:9"];

describe("fullCrop", () => {
  it("is the whole shot when the shapes match", () => {
    expect(fullCrop(UHD, H)).toEqual({ x: 0, y: 0, w: 1, h: 1 });
    expect(fullCrop(PHONE, V)).toEqual({ x: 0, y: 0, w: 1, h: 1 });
  });
  it("is a centred slice of the format's shape otherwise", () => {
    const c = fullCrop(UHD, V);
    expect(c.h).toBe(1);
    expect(c.w).toBeCloseTo(0.3164, 4);
    expect(c.x + c.w / 2).toBeCloseTo(0.5, 4);
    expect(matchesShape(UHD, c, V)).toBe(true);
    const sq = fullCrop(PHONE, FORMAT_SIZES["1:1"]);
    expect(sq.w).toBe(1);
    expect(sq.h).toBeCloseTo(0.5625, 4);
  });
});

describe("moveCrop", () => {
  const c = { x: 0.2, y: 0.2, w: 0.4, h: 0.4 };
  it("stays inside the shot", () => {
    expect(moveCrop(c, 0.9, -0.9)).toMatchObject({ x: 0.6, y: 0, w: 0.4, h: 0.4 });
  });
  it("snaps its centre to the middle", () => {
    const m = moveCrop(c, 0.09, 0, [0.02, 0.02]);
    expect(m.x).toBe(0.3);
    expect(m.snapped).toBe(true);
    expect(moveCrop(c, 0.05, 0, [0.02, 0.02]).snapped).toBe(false);
  });
});

describe("resizeCrop", () => {
  it("keeps the opposite corner and the format's shape", () => {
    const c0 = fullCrop(UHD, H);
    const r = resizeCrop(c0, "nw", { x: 0.5, y: 0.1 }, UHD, H);
    expect(r.x + r.w).toBeCloseTo(1, 4);
    expect(r.y + r.h).toBeCloseTo(1, 4);
    expect(r.w).toBeCloseTo(0.9, 4); // the y distance asks for the bigger frame
    expect(matchesShape(UHD, r, H)).toBe(true);
  });
  it("stops at the edges of the shot", () => {
    const c0 = { x: 0.4, y: 0, w: 0.2, h: 1 };
    const r = resizeCrop(c0, "se", { x: 1, y: 1 }, PHONE, V);
    expect(r.h).toBeLessThanOrEqual(1);
    expect(r.x + r.w).toBeLessThanOrEqual(1 + 1e-4);
    expect(matchesShape(PHONE, r, V)).toBe(true);
  });
  it("has a smallest size", () => {
    const r = resizeCrop({ x: 0, y: 0, w: 0.5, h: 0.5 }, "se", { x: 0, y: 0 }, UHD, H);
    expect(r.h * UHD[1]).toBeGreaterThanOrEqual(0.08 * 3840 - 1);
  });
  it("follows a crop on a rotated (upright) shot", () => {
    const r = resizeCrop(fullCrop(PHONE, H), "se", { x: 1, y: 1 }, PHONE, H);
    expect(r.w).toBeLessThanOrEqual(1);
    expect(matchesShape(PHONE, r, H)).toBe(true);
  });
});

describe("refit", () => {
  it("keeps the centre and zoom, and comes back", () => {
    const c = { x: 0.5, y: 0.5, w: 0.5, h: 0.5 };
    const v = refit(UHD, c, H, V);
    expect(v.h).toBe(0.5);
    expect(v.x + v.w / 2).toBeCloseTo(0.75, 3);
    const back = refit(UHD, v, V, H);
    expect(back.w).toBeCloseTo(0.5, 3);
    expect(back.x).toBeCloseTo(0.5, 3);
  });
});

describe("sharpness", () => {
  it("is sharp when the crop holds enough pixels", () => {
    expect(sharpness(UHD, { x: 0, y: 0, w: 1, h: 1 }, { width: 3840, height: 2160 })).toEqual({
      pixels: [3840, 2160],
      scale: 1,
      soft: false,
    });
  });
  it("warns above 1.25×", () => {
    const s = sharpness(UHD, { x: 0, y: 0, w: 0.5, h: 0.5 }, { width: 3840, height: 2160 });
    expect(s.scale).toBe(2);
    expect(s.soft).toBe(true);
  });
});

describe("layouts", () => {
  it("frame view fits the shot in the stage", () => {
    expect(frameLayout(1600, 900, PHONE).pic).toEqual({ left: (1600 - 506.25) / 2, top: 0, width: 506.25, height: 900 });
  });
  it("output view makes the crop fill the format's frame", () => {
    const crop = fullCrop(UHD, V);
    const { win, pic } = outputLayout(1600, 900, UHD, crop, V);
    expect(win.height).toBe(900);
    expect(win.width).toBeCloseTo(506.25, 2);
    // The crop's left edge lands on the window's left edge, and its width fills it.
    expect(pic.left + crop.x * pic.width).toBeCloseTo(0, 1);
    expect(crop.w * pic.width).toBeCloseTo(win.width, 1);
    expect(pic.height).toBeCloseTo(900, 2);
  });
  it("letterboxes a crop of another shape", () => {
    const { win, pic } = outputLayout(1600, 900, UHD, { x: 0, y: 0, w: 1, h: 1 }, V);
    expect(pic.width).toBeCloseTo(win.width, 2);
    expect(pic.top).toBeGreaterThan(0);
  });
});
