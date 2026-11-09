<script lang="ts">
  import { claude } from "../lib/claude.svelte";
  import { live } from "../lib/live.svelte";
  import { displaySize, resLabel } from "../lib/format";
  import ExportPanel from "./ExportPanel.svelte";

  let creating = $state(false);
  let exporting = $state(false);

  /** The export in progress (or next in line), for the chip. */
  const active = $derived(
    live.renders.find((r) => r.status === "working") ?? [...live.renders].reverse().find((r) => r.status === "queued"),
  );
  let newName = $state("");

  const sources = $derived.by(() => {
    // Smallest first, as in "4K + 8K".
    const sizes = new Map<string, number>();
    for (const v of live.videos) {
      const label = resLabel(v);
      const size = displaySize(v);
      if (label && size) sizes.set(label, Math.max(...size));
    }
    return [...sizes].sort((a, b) => a[1] - b[1]).map(([label]) => label);
  });

  // `pending` already includes the item being worked on.
  const working = $derived(live.jobs?.pending ?? 0);

  const connLabel = $derived(
    {
      connecting: "Connecting…",
      live: "Live",
      reconnecting: "Reconnecting…",
      refused: "Refused",
      "no-token": "No session",
    }[live.connection],
  );

  function onProject(e: Event) {
    const name = (e.currentTarget as HTMLSelectElement).value;
    if (name && name !== live.project) live.openProject(name);
  }

  async function create(e: SubmitEvent) {
    e.preventDefault();
    const name = newName.trim();
    if (!name) return;
    if (await live.createProject(name)) {
      creating = false;
      newName = "";
    }
  }
</script>

<header class="appbar">
  <div class="brand"><span class="dot" aria-hidden="true"></span>Cutroom</div>

  {#if creating}
    <form class="newproj" onsubmit={create}>
      <!-- svelte-ignore a11y_autofocus -->
      <input
        bind:value={newName}
        placeholder="trip-name"
        aria-label="New project name"
        pattern="[a-z0-9][a-z0-9_\-]*"
        maxlength="64"
        title="Lowercase letters, numbers, - and _"
        autofocus
      />
      <button class="btn sm primary" type="submit" disabled={!newName.trim()}>Create</button>
      <button class="btn sm" type="button" onclick={() => (creating = false)}>Cancel</button>
    </form>
  {:else}
    <div class="proj">
      {#if live.projects.length > 0}
        <select value={live.project ?? ""} onchange={onProject} aria-label="Project">
          {#if !live.project}<option value="" disabled>Pick a project</option>{/if}
          {#each live.projects as p (p)}<option value={p}>{p}</option>{/each}
        </select>
      {/if}
      <button class="btn sm" type="button" onclick={() => (creating = true)}>New project</button>
    </div>
  {/if}

  <div class="chips">
    <span class="chip">Preview · 960×540 proxies</span>
    {#if sources.length}<span class="chip">Sources · {sources.join(" + ")}</span>{/if}
    {#if live.timeline}
      <span class="chip">Export · {live.timeline.format.width}×{live.timeline.format.height}</span>
    {/if}
    {#if active?.status === "working"}
      <button class="chip render" type="button" onclick={() => (exporting = true)}
        >Exporting · {Math.round(active.progress * 100)}%</button
      >
    {:else if active}
      <button class="chip render" type="button" onclick={() => (exporting = true)}
        >Export queued · runs when idle</button
      >
    {/if}
    {#if working > 0}
      <span class="chip busy">Preparing · {working} {working === 1 ? "file" : "files"}</span>
    {/if}
    {#if live.jobs && !live.jobs.ffmpeg}
      <span class="chip bad" title="Install FFmpeg and restart Cutroom to import media">FFmpeg not found</span>
    {/if}
  </div>

  <span class="conn {live.connection}" role="status">{connLabel}</span>

  <div class="actions">
    <button
      class="btn"
      type="button"
      disabled={!live.undo || live.busy || claude.locked || live.connection !== "live"}
      title={live.undo ? `Undo: ${live.undo.label}` : "Nothing to undo"}
      onclick={() => live.undoLast()}>Undo</button
    >
    <button
      class="btn"
      type="button"
      disabled={!live.redo || live.busy || claude.locked || live.connection !== "live"}
      title={live.redo ? `Redo: ${live.redo.label}` : "Nothing to redo"}
      onclick={() => live.redoLast()}>Redo</button
    >
    <div class="export">
      <button
        class="btn primary"
        type="button"
        aria-expanded={exporting}
        onclick={() => (exporting = !exporting)}>Export…</button
      >
      {#if exporting}<ExportPanel onclose={() => (exporting = false)} />{/if}
    </div>
  </div>
</header>

<style>
  .appbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px 16px;
    padding: 10px 14px;
    border-bottom: 1px solid var(--line);
    background: var(--panel-2);
  }
  .brand {
    font: 700 0.95rem/1 var(--display);
    font-stretch: 115%;
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .dot {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: var(--you);
  }
  .proj,
  .newproj {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  select,
  input {
    font: 0.8rem var(--mono);
    background: var(--panel);
    border: 1px solid var(--line);
    border-radius: 6px;
    padding: 4px 8px;
    max-width: 14rem;
  }
  input:invalid {
    border-color: var(--warn);
  }
  .chips {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    flex: 1;
    min-width: 0;
  }
  .chip {
    font: 500 0.7rem/1 var(--mono);
    letter-spacing: 0.03em;
    padding: 5px 8px;
    border-radius: 4px;
    border: 1px solid var(--line);
    color: var(--muted);
    white-space: nowrap;
  }
  button.chip {
    cursor: pointer;
    background: none;
  }
  .chip.render {
    color: var(--claude);
    border-color: var(--claude);
    background: var(--claude-soft);
  }
  .export {
    position: relative;
  }
  .chip.busy {
    color: var(--claude);
    border-color: var(--claude);
    background: var(--claude-soft);
  }
  .chip.bad {
    color: var(--warn);
    border-color: var(--warn);
    background: var(--warn-soft);
  }
  .conn {
    font: 500 0.7rem/1 var(--mono);
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--muted);
  }
  .conn::before {
    content: "";
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--muted);
  }
  .conn.live::before {
    background: var(--ok);
  }
  .conn.reconnecting::before,
  .conn.connecting::before {
    background: var(--you);
    animation: pulse 1s infinite alternate;
  }
  .conn.refused,
  .conn.no-token {
    color: var(--warn);
  }
  .conn.refused::before,
  .conn.no-token::before {
    background: var(--warn);
  }
  @keyframes pulse {
    from {
      opacity: 0.3;
    }
    to {
      opacity: 1;
    }
  }
  .actions {
    display: flex;
    gap: 8px;
  }
</style>
