/** Scene changes and speech ranges of a video, fetched once per analysis for trim snapping. */

import { api } from "./api";
import type { SourceMarks } from "./edit";

const cache = new Map<string, SourceMarks>();
const loading = new Map<string, Promise<SourceMarks | null>>();

/** Marks already fetched for this project and media ID, or null. */
export function cachedMarks(project: string, mediaId: string): SourceMarks | null {
  return cache.get(`${project}/${mediaId}`) ?? null;
}

/** Fetch the marks once the analysis is ready. Not-ready and failed requests aren't cached. */
export function loadMarks(project: string, mediaId: string): Promise<SourceMarks | null> {
  const key = `${project}/${mediaId}`;
  const hit = cache.get(key);
  if (hit) return Promise.resolve(hit);
  let p = loading.get(key);
  if (!p) {
    p = api<{ status: string } & SourceMarks>(`/media/${encodeURIComponent(mediaId)}/analysis`)
      .then((r) => {
        if (r.status !== "ready") return null;
        const marks = { scenes: r.scenes ?? [], speechRanges: r.speechRanges ?? [] };
        cache.set(key, marks);
        return marks;
      })
      .catch(() => null)
      .finally(() => loading.delete(key));
    loading.set(key, p);
  }
  return p;
}
