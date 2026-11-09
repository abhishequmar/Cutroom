/**
 * Frame box maths: crops as fractions of the upright source frame, fitted to the
 * sequence format. Pure, tested in frame.test.ts. Mirrors `server/cutroom/framing.py`
 * and the sharpness report in `stills.py`.
 */

import type { Aspect, Crop, Format } from "./types";

export type Size = readonly [number, number];
export type Handle = "nw" | "ne" | "sw" | "se";

export interface Rect {
  left: number;
  top: number;
  width: number;
  height: number;
}

/** 4K-class output sizes per aspect, as the MCP `set_format` tool uses. */
export const FORMAT_SIZES: Record<Aspect, Size> = {
  "16:9": [3840, 2160],
  "9:16": [2160, 3840],
  "1:1": [2160, 2160],
  "4:5": [2160, 2700],
};

/** Enlarging the crop more than this at export shows as softness (`stills.SOFT_SCALE`). */
export const SOFT_SCALE = 1.25;
/** The smallest frame the box allows, as a fraction of the shot's longer side. */
export const MIN_SIDE = 0.08;
const SHAPE_TOLERANCE = 0.02;

const r4 = (x: number) => Math.round(x * 1e4) / 1e4;
const clamp = (x: number, lo: number, hi: number) => Math.min(Math.max(x, lo), hi);

/** h = w * k gives a crop whose pixel shape matches the output. */
export function shapeK(size: Size, out: Size): number {
  return (size[0] * out[1]) / (size[1] * out[0]);
}

/** The largest centred frame of the output's shape. */
export function fullCrop(size: Size, out: Size): Crop {
  const k = shapeK(size, out);
  let w = 1;
  let h = k;
  if (h > 1) {
    h = 1;
    w = 1 / k;
  }
  w = r4(w);
  h = r4(h);
  return { x: r4((1 - w) / 2), y: r4((1 - h) / 2), w, h };
}

/** Does the crop's pixel shape match the output (so the export fills it with no bars)? */
export function matchesShape(size: Size, crop: Crop, out: Size): boolean {
  const actual = (crop.w * size[0]) / (crop.h * size[1]);
  return Math.abs(actual / (out[0] / out[1]) - 1) <= SHAPE_TOLERANCE;
}

/**
 * Move a crop by (dx, dy) fractions, kept inside the shot. Its centre snaps to the
 * middle of the shot within `snap` (fractions of width, height).
 */
export function moveCrop(c0: Crop, dx: number, dy: number, snap: Size = [0, 0]): Crop & { snapped: boolean } {
  let x = clamp(c0.x + dx, 0, 1 - c0.w);
  let y = clamp(c0.y + dy, 0, 1 - c0.h);
  let snapped = false;
  if (Math.abs(x + c0.w / 2 - 0.5) < snap[0]) {
    x = (1 - c0.w) / 2;
    snapped = true;
  }
  if (Math.abs(y + c0.h / 2 - 0.5) < snap[1]) {
    y = (1 - c0.h) / 2;
    snapped = true;
  }
  return { x: r4(x), y: r4(y), w: c0.w, h: c0.h, snapped };
}

/**
 * Resize from a corner to the pointer at `p` (fractions of the shot), keeping the
 * opposite corner where it is and the output's shape. Stops at the edges of the shot.
 */
export function resizeCrop(c0: Crop, handle: Handle, p: { x: number; y: number }, size: Size, out: Size): Crop {
  const k = shapeK(size, out);
  const east = handle.includes("e");
  const south = handle.includes("s");
  const ax = east ? c0.x : c0.x + c0.w;
  const ay = south ? c0.y : c0.y + c0.h;
  const maxW = Math.min(east ? 1 - ax : ax, (south ? 1 - ay : ay) / k);
  // The frame's shorter side stays at least MIN_SIDE of the shot's longer side, in pixels.
  const least = MIN_SIDE * Math.max(size[0], size[1]);
  const minW = Math.min(maxW, Math.max(least / size[0], least / (k * size[1])));
  // Follow whichever of the pointer's two distances asks for the bigger frame.
  const want = Math.max((east ? p.x - ax : ax - p.x), (south ? p.y - ay : ay - p.y) / k);
  const w = clamp(want, Math.max(minW, 1e-3), maxW);
  const h = w * k;
  return { x: r4(east ? ax : ax - w), y: r4(south ? ay : ay - h), w: r4(w), h: r4(h) };
}

/** Fit a crop to a new output shape, keeping its centre and zoom (as `framing.refit`). */
export function refit(size: Size, crop: Crop, from: Size, to: Size): Crop {
  const before = fullCrop(size, from);
  const after = fullCrop(size, to);
  const zoom = Math.min(1, Math.max(crop.w / before.w, crop.h / before.h));
  const w = r4(after.w * zoom);
  const h = r4(after.h * zoom);
  const cx = crop.x + crop.w / 2;
  const cy = crop.y + crop.h / 2;
  return { x: r4(clamp(cx - w / 2, 0, 1 - w)), y: r4(clamp(cy - h / 2, 0, 1 - h)), w, h };
}

export interface Sharpness {
  /** The crop's size in the original, in pixels. */
  pixels: Size;
  /** How much the export enlarges it; under 1 means it is scaled down. */
  scale: number;
  soft: boolean;
}

export function sharpness(size: Size, crop: Crop, fmt: Pick<Format, "width" | "height">): Sharpness {
  const cw = Math.round(size[0] * crop.w);
  const ch = Math.round(size[1] * crop.h);
  const scale = Math.max(fmt.width / cw, fmt.height / ch);
  return { pixels: [cw, ch], scale, soft: scale > SOFT_SCALE };
}

/** The largest rectangle of `aspect` (width / height) centred in a box. */
export function contain(aspect: number, boxW: number, boxH: number): Rect {
  let width = boxW;
  let height = boxW / aspect;
  if (height > boxH) {
    height = boxH;
    width = boxH * aspect;
  }
  return { left: (boxW - width) / 2, top: (boxH - height) / 2, width, height };
}

export interface Layout {
  /** The visible window in the stage: the whole stage, or the output frame. */
  win: Rect;
  /** Where the whole picture sits, relative to the window. */
  pic: Rect;
}

/** Frame view: the whole shot fitted in the stage, crop box drawn over it. */
export function frameLayout(stageW: number, stageH: number, size: Size): Layout {
  return { win: { left: 0, top: 0, width: stageW, height: stageH }, pic: contain(size[0] / size[1], stageW, stageH) };
}

/**
 * Output view: the format's frame fitted in the stage, and the picture placed so the
 * crop fills it. A crop of another shape is fitted inside with bars, as the export does.
 */
export function outputLayout(stageW: number, stageH: number, size: Size, crop: Crop, out: Size): Layout {
  const win = contain(out[0] / out[1], stageW, stageH);
  const inner = contain((crop.w * size[0]) / (crop.h * size[1]), win.width, win.height);
  const width = inner.width / crop.w;
  const height = inner.height / crop.h;
  return {
    win,
    pic: { left: inner.left - crop.x * width, top: inner.top - crop.y * height, width, height },
  };
}

export function sameCrop(a: Crop, b: Crop, eps = 5e-4): boolean {
  return Math.abs(a.x - b.x) < eps && Math.abs(a.y - b.y) < eps && Math.abs(a.w - b.w) < eps && Math.abs(a.h - b.h) < eps;
}
