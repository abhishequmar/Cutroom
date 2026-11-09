<script lang="ts">
  /** The export queue: pick a size, queue the timeline as it is now, and follow each export to its file. */
  import { live } from "../lib/live.svelte";
  import { bytes, clockTime, duration, secs } from "../lib/format";
  import type { Render, RenderPreset } from "../lib/types";

  let { onclose }: { onclose: () => void } = $props();

  let preset = $state<RenderPreset>("full");

  const t = $derived(live.timeline);
  const sizes = $derived.by(() => {
    const f = t?.format;
    if (!f) return null;
    const even = (n: number) => Math.max(2, Math.round(n / 2) * 2);
    return { full: [f.width, f.height], half: [even(f.width / 2), even(f.height / 2)] } as const;
  });
  const length = $derived(t ? duration(t) : 0);
  const songs = $derived(t ? t.audio.soundtracks.reduce((n, s) => n + s.items.length, 0) : 0);

  /** The clips' own frame rate, when they all share one that the sequence doesn't use. */
  const clipRate = $derived.by(() => {
    if (!t || t.sequence.length === 0) return null;
    const rates = new Set<number>();
    for (const c of t.sequence) {
      const fps = live.media[c.source]?.info?.fps;
      if (fps) rates.add(Math.round(fps * 1000) / 1000);
    }
    if (rates.size !== 1) return null;
    const [fps] = rates;
    return Math.abs(fps - t.format.fps) > 0.01 ? fps : null;
  });

  const canQueue = $derived(!!t && t.sequence.length > 0 && live.connection === "live" && !!live.jobs?.ffmpeg);

  function fpsLabel(fps: number): string {
    return Number.isInteger(fps) ? String(fps) : fps.toFixed(2);
  }

  function useClipRate() {
    if (!t || clipRate === null) return;
    const f = t.format;
    live.commands([{ type: "set_format", aspect: f.aspect, width: f.width, height: f.height, fps: clipRate }]);
  }

  function status(r: Render): string {
    switch (r.status) {
      case "queued":
        return "Queued · runs when nothing else is preparing";
      case "working":
        return `${r.step ?? "Working"} · ${Math.round(r.progress * 100)}%`;
      case "done": {
        const took = r.seconds ? ` · made in ${secs(r.seconds)}` : "";
        return `Done${r.size ? ` · ${bytes(r.size)}` : ""}${took}`;
      }
      case "failed":
        return r.error ?? "Failed";
      case "cancelled":
        return "Cancelled";
    }
  }

  function onkey(e: KeyboardEvent) {
    if (e.key === "Escape") onclose();
  }
</script>

<svelte:window onkeydown={onkey} />

<div class="panel" role="dialog" aria-label="Export">
  <div class="head">
    <h2>Export</h2>
    <button class="btn sm" type="button" onclick={onclose}>Close</button>
  </div>

  {#if t && sizes}
    <fieldset>
      <legend>Size</legend>
      <label
        ><input type="radio" name="preset" value="full" bind:group={preset} /> Full · {sizes.full[0]}×{sizes.full[1]}</label
      >
      <label
        ><input type="radio" name="preset" value="half" bind:group={preset} /> Half · {sizes.half[0]}×{sizes.half[1]}
        <span class="muted">(smaller file, somewhat quicker)</span></label
      >
    </fieldset>
    <p class="facts">
      {fpsLabel(t.format.fps)} fps · {secs(length)} · {t.sequence.length}
      {t.sequence.length === 1 ? "clip" : "clips"} · {songs}
      {songs === 1 ? "song" : "songs"} · H.264 + AAC, from the originals
    </p>
    {#if clipRate !== null}
      <div class="quality warn">
        The sequence is {fpsLabel(t.format.fps)} fps but the clips are {fpsLabel(clipRate)} fps, so the export would drop
        or repeat frames.
        <button class="btn sm" type="button" onclick={useClipRate} disabled={live.busy}
          >Use {fpsLabel(clipRate)} fps</button
        >
      </div>
    {/if}
    <div class="go">
      <button
        class="btn primary"
        type="button"
        disabled={!canQueue || live.busy}
        onclick={() => live.queueRender(preset)}>Queue export</button
      >
      <span class="muted">
        {#if t.sequence.length === 0}Add clips to the timeline first.
        {:else if !live.jobs?.ffmpeg}Install FFmpeg to export.
        {:else}Exports version {t.version}; later edits don't change it.{/if}
      </span>
    </div>
  {/if}

  {#if live.renders.length}
    <h3>Exports</h3>
    <ul class="list">
      {#each live.renders.slice(0, 8) as r (r.id)}
        <li class={r.status}>
          <div class="row">
            <span class="name" title={r.path ?? undefined}>{r.name ?? `${r.width}×${r.height} · v${r.version}`}</span>
            <span class="when">{clockTime(r.queuedAt)}</span>
          </div>
          <div class="row">
            <span class="status" role={r.status === "failed" ? "alert" : undefined}>{status(r)}</span>
            {#if r.status === "queued" || r.status === "working"}
              <button class="btn sm" type="button" onclick={() => live.cancelRender(r.id)}>Cancel</button>
            {:else if r.status === "done"}
              <button class="btn sm" type="button" onclick={() => live.revealRender(r.id)}>Show in folder</button>
            {/if}
          </div>
          {#if r.status === "working"}
            <div class="bar" role="progressbar" aria-valuenow={Math.round(r.progress * 100)} aria-valuemin="0" aria-valuemax="100">
              <span style:width="{r.progress * 100}%"></span>
            </div>
          {/if}
          {#if r.note}<p class="note">{r.note}</p>{/if}
        </li>
      {/each}
    </ul>
  {/if}
</div>

<style>
  .panel {
    position: absolute;
    top: calc(100% + 8px);
    right: 0;
    z-index: 30;
    width: min(420px, calc(100vw - 24px));
    max-height: min(560px, calc(100vh - 80px));
    overflow: auto;
    padding: 12px 14px 14px;
    border: 1px solid var(--line);
    border-radius: 10px;
    background: var(--panel);
    color: var(--fg);
    box-shadow: 0 18px 50px -20px rgba(0, 0, 0, 0.6);
    display: flex;
    flex-direction: column;
    gap: 10px;
    text-align: left;
  }
  .head {
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  h2,
  h3 {
    margin: 0;
    font: 600 0.9rem/1.2 var(--display);
  }
  h3 {
    font-size: 0.75rem;
    color: var(--muted);
    text-transform: uppercase;
    letter-spacing: 0.06em;
    margin-top: 4px;
  }
  fieldset {
    border: 0;
    padding: 0;
    margin: 0;
    display: grid;
    gap: 6px;
    font-size: 0.85rem;
  }
  legend {
    font-size: 0.75rem;
    color: var(--muted);
    margin-bottom: 4px;
  }
  label {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .facts {
    margin: 0;
    font: 0.75rem/1.5 var(--mono);
    color: var(--muted);
  }
  .muted {
    color: var(--muted);
    font-size: 0.78rem;
  }
  .quality.warn {
    font-size: 0.8rem;
    line-height: 1.45;
    padding: 8px 10px;
    border-radius: 6px;
    color: var(--warn);
    background: var(--warn-soft);
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 6px;
  }
  .go {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
  }
  .list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    gap: 8px;
  }
  .list li {
    border: 1px solid var(--line);
    border-radius: 8px;
    padding: 8px 10px;
    display: grid;
    gap: 6px;
    font-size: 0.8rem;
  }
  .list li.working {
    border-color: var(--claude);
  }
  .list li.done .status {
    color: var(--ok);
  }
  .list li.failed .status {
    color: var(--warn);
  }
  .list li.cancelled {
    opacity: 0.7;
  }
  .row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
  }
  .name {
    font-family: var(--mono);
    font-size: 0.75rem;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
  }
  .when {
    font: 0.7rem var(--mono);
    color: var(--muted);
    flex-shrink: 0;
  }
  .status {
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .bar {
    height: 4px;
    border-radius: 2px;
    background: var(--panel-2);
    overflow: hidden;
  }
  .bar span {
    display: block;
    height: 100%;
    background: var(--claude);
    transition: width 0.25s linear;
  }
  .note {
    margin: 0;
    font-size: 0.75rem;
    color: var(--muted);
  }
</style>
