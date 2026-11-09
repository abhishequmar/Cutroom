<script lang="ts">
  import { live } from "../lib/live.svelte";
  import { ui } from "../lib/ui.svelte";
  import { displaySize, duration, timecode } from "../lib/format";

  const ASPECTS = ["16:9", "9:16", "1:1", "4:5"] as const;

  // Show what you picked in the bin, else the first clip on the timeline.
  const shown = $derived.by(() => {
    const picked = ui.selected ? live.media[ui.selected] : undefined;
    if (picked?.kind === "video") return picked;
    const first = live.timeline?.sequence[0];
    return first ? live.media[first.source] : undefined;
  });
  const size = $derived(shown ? displaySize(shown) : null);
  const fps = $derived(live.timeline?.format.fps ?? 25);
  const total = $derived(live.timeline ? duration(live.timeline) : 0);
</script>

<section class="viewer" aria-label="Preview">
  <div class="vbar">
    <span class="title">{shown?.name ?? "Preview"}</span>
    <div class="fmt">
      <span class="seg-label">Format</span>
      <div class="seg" role="group" aria-label="Sequence format">
        {#each ASPECTS as a (a)}
          <button type="button" class:on={live.timeline?.format.aspect === a} disabled title="Changing format comes with the frame box"
            >{a}</button
          >
        {/each}
      </div>
    </div>
  </div>

  <div class="stage">
    {#if shown?.files.thumb}
      <img src={shown.files.thumb} alt="" />
    {/if}
    <span class="badge">PROXY 960×540</span>
    {#if size}<span class="badge r">SOURCE {size[0]}×{size[1]}</span>{/if}
    {#if !shown}
      <p class="msg">Import footage, then pick a clip to see it here.</p>
    {:else}
      <p class="msg small">Still from the original. Playback comes next.</p>
    {/if}
  </div>

  <div class="transport">
    <button class="btn playbtn" type="button" aria-label="Play" disabled>
      <svg viewBox="0 0 12 12" aria-hidden="true"><path d="M2 1 L11 6 L2 11 Z" /></svg>
    </button>
    <span class="tc">{timecode(0, fps)}</span><span class="tc dim">/</span><span class="tc dim">{timecode(total, fps)}</span>
  </div>
</section>

<style>
  .viewer {
    grid-area: view;
    min-width: 0;
    padding: 12px;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .vbar {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
  }
  .title {
    font-size: 0.82rem;
    color: var(--muted);
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .fmt {
    display: flex;
    align-items: center;
  }
  .seg-label {
    font: 0.68rem var(--mono);
    color: var(--muted);
    margin-right: 6px;
  }
  .seg button:disabled {
    cursor: default;
  }
  .stage {
    position: relative;
    aspect-ratio: 16 / 9;
    max-width: 100%;
    background: var(--stage);
    border-radius: 4px;
    overflow: hidden;
    display: grid;
    place-items: center;
  }
  .stage img {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    object-fit: contain;
  }
  .badge {
    position: absolute;
    left: 8px;
    top: 8px;
    font: 500 0.64rem/1 var(--mono);
    letter-spacing: 0.08em;
    padding: 4px 6px;
    border-radius: 3px;
    background: rgba(3, 4, 8, 0.7);
    color: #e7e9ee;
  }
  .badge.r {
    left: auto;
    right: 8px;
  }
  .msg {
    position: relative;
    color: #959cab;
    font-size: 0.85rem;
    padding: 0 16px;
    text-align: center;
  }
  .msg.small {
    position: absolute;
    bottom: 8px;
    left: 8px;
    padding: 4px 6px;
    font-size: 0.7rem;
    border-radius: 3px;
    background: rgba(3, 4, 8, 0.7);
    color: #c5cad4;
  }
  .transport {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
  }
  .playbtn {
    width: 34px;
    height: 30px;
    padding: 0;
    display: grid;
    place-items: center;
  }
  .playbtn svg {
    width: 12px;
    height: 12px;
    fill: currentColor;
  }
  .tc {
    font: 500 0.9rem var(--mono);
    font-variant-numeric: tabular-nums;
  }
  .tc.dim {
    color: var(--muted);
    font-weight: 400;
  }
</style>
