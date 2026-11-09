<script lang="ts">
  import { api, ApiError } from "../lib/api";
  import { live } from "../lib/live.svelte";
  import { ui } from "../lib/ui.svelte";
  import { bytes } from "../lib/format";
  import type { FolderListing } from "../lib/types";

  const LAST_KEY = "cutroom.lastFolder";

  let dialog: HTMLDialogElement;
  let listing = $state<FolderListing | null>(null);
  let error = $state<string | null>(null);
  let loading = $state(false);
  let unchecked = $state<Set<string>>(new Set());
  let recursive = $state(false);
  let result = $state<string | null>(null);

  const files = $derived(listing?.files ?? []);
  const chosen = $derived(files.filter((f) => !unchecked.has(f.path)));
  const videos = $derived(chosen.filter((f) => f.kind === "video").length);
  const songs = $derived(chosen.length - videos);

  function remembered(): string | null {
    try {
      return localStorage.getItem(LAST_KEY);
    } catch {
      return null;
    }
  }

  async function go(path: string | null) {
    loading = true;
    error = null;
    try {
      listing = await api<FolderListing>(path ? `/folders?path=${encodeURIComponent(path)}` : "/folders");
      unchecked = new Set();
      if (listing.path) {
        try {
          localStorage.setItem(LAST_KEY, listing.path);
        } catch {
          /* storage blocked */
        }
      }
    } catch (e) {
      error = e instanceof ApiError ? e.message : "Couldn't list that folder.";
      if (!listing) listing = await api<FolderListing>("/folders").catch(() => null);
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    if (ui.importing && !dialog.open) {
      result = null;
      dialog.showModal();
      go(remembered());
    } else if (!ui.importing && dialog.open) {
      dialog.close();
    }
  });

  function toggle(path: string) {
    const next = new Set(unchecked);
    if (next.has(path)) next.delete(path);
    else next.add(path);
    unchecked = next;
  }

  async function importNow() {
    if (!listing?.path) return;
    // Everything in the folder: send the folder (with subfolders if asked). Otherwise the picked files.
    const whole = unchecked.size === 0;
    const paths = whole ? [listing.path] : chosen.map((f) => f.path);
    const r = await live.importPaths(paths, whole && recursive);
    if (!r) return;
    const parts = [`Added ${r.added.length}`];
    if (r.alreadyInBin.length) parts.push(`${r.alreadyInBin.length} already in the bin`);
    if (r.skipped.length) parts.push(`${r.skipped.length} skipped`);
    result = parts.join(" · ");
    if (r.added.length) {
      ui.binTab = r.added[0].kind;
      ui.importing = false;
    }
  }

  const canImport = $derived(!!listing?.path && (chosen.length > 0 || (recursive && unchecked.size === 0)));
</script>

<dialog bind:this={dialog} onclose={() => (ui.importing = false)} aria-labelledby="picker-title">
  <div class="head">
    <h2 id="picker-title">Import media</h2>
    <button class="x" type="button" aria-label="Close" onclick={() => (ui.importing = false)}>×</button>
  </div>

  {#if listing}
    <div class="roots">
      {#each listing.roots as r (r.path)}
        <button class="btn sm" type="button" onclick={() => go(r.path)}>{r.name}</button>
      {/each}
    </div>
    <div class="where">
      <button class="btn sm" type="button" disabled={!listing.parent} onclick={() => go(listing!.parent)}>Up</button>
      <span class="path" title={listing.path ?? ""}>{listing.path ?? "Pick a place to start"}</span>
    </div>
  {/if}

  {#if error}<p class="err">{error}</p>{/if}

  <div class="list" aria-busy={loading}>
    {#if listing?.path}
      {#each listing.folders as f (f.path)}
        <button type="button" class="row folder" onclick={() => go(f.path)}>
          <span class="ico" aria-hidden="true">▸</span>{f.name}
        </button>
      {/each}
      {#each files as f (f.path)}
        <label class="row file">
          <input type="checkbox" checked={!unchecked.has(f.path)} onchange={() => toggle(f.path)} />
          <span class="fname">{f.name}</span>
          <span class="kind {f.kind}">{f.kind === "video" ? "Video" : "Song"}</span>
          <span class="size">{bytes(f.size)}</span>
        </label>
      {/each}
      {#if listing.folders.length === 0 && files.length === 0}
        <p class="none">No folders or media files here.</p>
      {/if}
    {/if}
  </div>

  <div class="foot">
    <label class="rec">
      <input type="checkbox" bind:checked={recursive} disabled={unchecked.size > 0} />
      Include subfolders
    </label>
    <span class="summary">
      {#if result}{result}{:else if listing?.path}{videos} {videos === 1 ? "clip" : "clips"}, {songs}
        {songs === 1 ? "song" : "songs"} picked{recursive && unchecked.size === 0 ? " (plus subfolders)" : ""}{/if}
    </span>
    <button class="btn" type="button" onclick={() => (ui.importing = false)}>Cancel</button>
    <button class="btn primary" type="button" disabled={!canImport || live.busy} onclick={importNow}>Import</button>
  </div>
</dialog>

<style>
  dialog {
    width: min(640px, calc(100vw - 32px));
    max-height: min(640px, calc(100vh - 32px));
    padding: 0;
    border: 1px solid var(--line);
    border-radius: 10px;
    background: var(--panel);
    color: var(--fg);
    box-shadow: 0 18px 50px -20px rgba(0, 0, 0, 0.6);
  }
  dialog[open] {
    display: flex;
    flex-direction: column;
  }
  dialog::backdrop {
    background: rgba(3, 4, 8, 0.6);
  }
  .head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 12px 14px 6px;
  }
  h2 {
    margin: 0;
    font: 700 1.05rem var(--display);
  }
  .x {
    background: none;
    border: 0;
    font-size: 1.3rem;
    line-height: 1;
    cursor: pointer;
    color: var(--muted);
  }
  .roots,
  .where {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
    padding: 4px 14px;
  }
  .path {
    font: 0.76rem var(--mono);
    color: var(--muted);
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    flex: 1;
  }
  .err {
    margin: 4px 14px;
    color: var(--warn);
    font-size: 0.8rem;
  }
  .list {
    margin: 6px 14px;
    border: 1px solid var(--line);
    border-radius: 6px;
    overflow: auto;
    min-height: 200px;
    flex: 1;
  }
  .list[aria-busy="true"] {
    opacity: 0.6;
  }
  .row {
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    padding: 5px 10px;
    font-size: 0.82rem;
    border: 0;
    border-bottom: 1px solid var(--line);
    background: none;
    text-align: left;
    cursor: pointer;
  }
  .row:hover {
    background: var(--panel-2);
  }
  .ico {
    color: var(--muted);
  }
  .fname {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .kind,
  .size {
    font: 0.66rem var(--mono);
    color: var(--muted);
  }
  .kind.song {
    color: var(--m1);
  }
  .none {
    padding: 12px;
    color: var(--muted);
    font-size: 0.8rem;
  }
  .foot {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    padding: 8px 14px 14px;
  }
  .rec {
    display: flex;
    gap: 6px;
    align-items: center;
    font-size: 0.8rem;
  }
  .summary {
    flex: 1;
    font: 0.72rem var(--mono);
    color: var(--muted);
    min-width: 8rem;
  }
</style>
