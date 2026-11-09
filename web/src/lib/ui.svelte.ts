/** Dashboard-only state: what you have picked in the bin and which tab is open. Never sent to the server. */

export type BinTab = "video" | "song";

class Ui {
  binTab = $state<BinTab>("video");
  /** The bin item shown in the viewer and inspector. */
  selected = $state<string | null>(null);
  importing = $state(false);
}

export const ui = new Ui();
