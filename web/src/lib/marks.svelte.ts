/**
 * Analysis marks per media item, fetched once each analysis is ready: scene changes and
 * speech ranges of videos (trim snapping, ducking) and the bars of songs (beat markers).
 * Reactive, so the timeline redraws its duck stripes and bar lines when they arrive.
 */

import { api } from "./api";
import type { SourceMarks } from "./edit";

export interface Marks extends SourceMarks {
  /** Songs: bar starts in song seconds. */
  bars?: number[];
  tempo?: number;
}

const loading = new Map<string, Promise<Marks | null>>();

class MarkStore {
  /** `project/mediaId` → marks. */
  byKey = $state.raw<Record<string, Marks>>({});

  get(project: string | null, mediaId: string): Marks | null {
    return project ? (this.byKey[`${project}/${mediaId}`] ?? null) : null;
  }

  /** Fetch the marks once the analysis is ready. Not-ready and failed requests aren't kept. */
  load(project: string, mediaId: string): Promise<Marks | null> {
    const key = `${project}/${mediaId}`;
    const hit = this.byKey[key];
    if (hit) return Promise.resolve(hit);
    let p = loading.get(key);
    if (!p) {
      p = api<{ status: string; kind?: string } & Marks>(`/media/${encodeURIComponent(mediaId)}/analysis`)
        .then((r) => {
          if (r.status !== "ready") return null;
          const marks: Marks =
            r.kind === "song" || r.bars
              ? { bars: r.bars ?? [], tempo: r.tempo }
              : { scenes: r.scenes ?? [], speechRanges: r.speechRanges ?? [] };
          this.byKey = { ...this.byKey, [key]: marks };
          return marks;
        })
        .catch(() => null)
        .finally(() => loading.delete(key));
      loading.set(key, p);
    }
    return p;
  }
}

export const marks = new MarkStore();

/** Marks already fetched for this project and media ID, or null. */
export function cachedMarks(project: string, mediaId: string): Marks | null {
  return marks.get(project, mediaId);
}

export function loadMarks(project: string, mediaId: string): Promise<Marks | null> {
  return marks.load(project, mediaId);
}
