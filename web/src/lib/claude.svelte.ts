/**
 * Watching Claude's edits land: which clips and songs to highlight, and the short lock
 * that keeps your hands off the timeline while Claude is in the middle of a pass.
 *
 * Claude's edits arrive as separate versions a moment apart. Each one locks the timeline
 * for a few seconds, so a run of edits keeps it locked and it unlocks once Claude stops.
 * Playing and seeking stay available; only editing waits.
 */

import { changedIds } from "./edit";
import type { Entry, Timeline } from "./types";

const LOCK_MS = 2500;
const FLASH_MS = 1900;

class ClaudeWatch {
  locked = $state(false);
  /** Clip and song IDs Claude just touched, highlighted for a moment. */
  flash = $state.raw<ReadonlySet<string>>(new Set());

  #unlock: ReturnType<typeof setTimeout> | undefined;

  /** Called by the live store for every new version. */
  saw(prev: Timeline | null, entry: Entry, next: Timeline): void {
    if (entry.who !== "claude") return;
    this.locked = true;
    clearTimeout(this.#unlock);
    this.#unlock = setTimeout(() => (this.locked = false), LOCK_MS);

    const ids = changedIds(prev, next);
    if (!ids.length) return;
    this.flash = new Set([...this.flash, ...ids]);
    setTimeout(() => {
      const left = new Set(this.flash);
      for (const id of ids) left.delete(id);
      this.flash = left;
    }, FLASH_MS);
  }

  reset(): void {
    clearTimeout(this.#unlock);
    this.locked = false;
    this.flash = new Set();
  }
}

export const claude = new ClaudeWatch();
