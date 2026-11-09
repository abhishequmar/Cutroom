/**
 * The frame box: which view the viewer shows, the crop being dragged or sent, format
 * changes, and full-resolution frame checks.
 *
 * A crop you drag is drawn from `draft` until the version it makes arrives (or the
 * server refuses it), so the box never jumps back while the request is in flight.
 */

import { api, ApiError } from "./api";
import { FORMAT_SIZES, sameCrop } from "./frame";
import { live } from "./live.svelte";
import type { Aspect, Clip, Crop } from "./types";

export type ViewMode = "frame" | "output";

/** What `POST /api/frame` reports. */
export interface FrameCheck {
  clip: string;
  source: string;
  name: string;
  at: number;
  sourceTime: number;
  crop: Crop;
  sourceSize: [number, number];
  cropPixels: [number, number];
  outputSize: [number, number];
  scale: number;
  warning?: string;
  sharpness?: string;
  path: string;
  url: string;
  viewUrl: string;
}

class FrameBox {
  view = $state<ViewMode>("frame");
  /** The crop being dragged (`base` null) or sent and waiting for its version (`base` = version it was sent from). */
  draft = $state.raw<{ clip: string; crop: Crop; base: number | null } | null>(null);
  /** The clip whose full-res still is being pulled. */
  checking = $state<string | null>(null);
  check = $state.raw<FrameCheck | null>(null);

  /** The crop to draw for a clip: your draft while it lasts, else the timeline's. */
  cropOf(clip: Clip): Crop {
    const d = this.draft;
    const version = live.timeline?.version ?? -1;
    if (d && d.clip === clip.id && (d.base === null || d.base === version)) return d.crop;
    return clip.crop;
  }

  drag(clip: string, crop: Crop): void {
    this.draft = { clip, crop, base: null };
  }

  cancel(): void {
    this.draft = null;
  }

  async commit(clip: Clip, crop: Crop): Promise<void> {
    const t = live.timeline;
    if (!t || sameCrop(crop, clip.crop)) {
      this.draft = null;
      return;
    }
    this.draft = { clip: clip.id, crop, base: t.version };
    const ok = await live.commands([{ type: "set_crop", clip: clip.id, ...crop }]);
    if (ok === null) this.draft = null;
  }

  async setFormat(aspect: Aspect): Promise<void> {
    const t = live.timeline;
    if (!t || t.format.aspect === aspect) return;
    const [width, height] = FORMAT_SIZES[aspect];
    await live.commands([{ type: "set_format", aspect, width, height }]);
  }

  /** Pull one still of the clip's crop from the original, `at` seconds into the clip (default its middle). */
  async checkFrame(clip: string, at?: number): Promise<void> {
    if (this.checking) return;
    this.checking = clip;
    try {
      this.check = await api<FrameCheck>("/frame", {
        method: "POST",
        body: JSON.stringify({ clip, ...(at === undefined ? {} : { at: Math.max(0, at) }) }),
      });
    } catch (e) {
      live.notice = e instanceof ApiError ? e.message : "The server didn't answer. Is start.bat still running?";
    } finally {
      this.checking = null;
    }
  }

  closeCheck(): void {
    this.check = null;
  }

  reset(): void {
    this.draft = null;
    this.check = null;
  }
}

export const frameBox = new FrameBox();
