/** Dashboard-only state: what you have picked in the bin and on the timeline, and which tab is open. */

export type BinTab = "video" | "song";

class Ui {
  binTab = $state<BinTab>("video");
  /** The bin item shown in the viewer and inspector. */
  selected = $state<string | null>(null);
  /** The clip or song picked on the timeline. Reported to the server so Claude can read it with get_selection. */
  clip = $state<string | null>(null);
  song = $state<string | null>(null);
  /** The soundtrack songs from the bin are placed on. */
  track = $state<string | null>(null);
  importing = $state(false);

  pickClip(id: string, source: string): void {
    this.clip = id;
    this.song = null;
    this.selected = source;
  }

  pickSong(id: string, source: string, track?: string): void {
    this.song = id;
    this.clip = null;
    this.selected = source;
    if (track) this.track = track;
  }
}

export const ui = new Ui();
