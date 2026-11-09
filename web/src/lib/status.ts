/** One status line per bin item: prep first, then analysis, then whether it is on the timeline. */

import type { MediaItem } from "./types";

export type Tone = "wait" | "work" | "bad" | "used" | "unused";

export interface ItemStatus {
  text: string;
  tone: Tone;
  /** 0–1 while something is running. */
  progress?: number;
  /** A retry button makes sense. */
  retry?: boolean;
}

const pct = (p: number) => `${Math.round(p * 100)}%`;

export function itemStatus(item: MediaItem, uses: number): ItemStatus {
  switch (item.status) {
    case "queued":
      return { text: "Waiting to prepare", tone: "wait" };
    case "working":
      return { text: `${item.step ?? "Preparing"} · ${pct(item.progress)}`, tone: "work", progress: item.progress };
    case "failed":
      return { text: item.error ?? "Couldn't prepare this file", tone: "bad", retry: true };
    case "missing":
      return { text: "The original file has moved or been deleted", tone: "bad", retry: true };
  }

  const a = item.analysis;
  if (a.status === "working") {
    return { text: `Analysing · ${a.step ?? "Starting"} · ${pct(a.progress)}`, tone: "work", progress: a.progress };
  }
  if (a.status === "failed") {
    return { text: `Analysis failed${a.error ? `: ${a.error}` : ""}`, tone: "bad", retry: true };
  }

  const place = item.kind === "video" ? "On timeline" : "On a soundtrack";
  if (uses > 0) {
    const tail = a.status === "waiting" ? " · analysis waiting" : "";
    return { text: `${place}${uses > 1 ? ` ${uses}×` : ""}${tail}`, tone: "used" };
  }
  return { text: a.status === "waiting" ? "Ready to use · analysis waiting" : "Unused", tone: "unused" };
}
