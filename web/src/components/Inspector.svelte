<script lang="ts">
  import { claude } from "../lib/claude.svelte";
  import { live } from "../lib/live.svelte";
  import { ui } from "../lib/ui.svelte";
  import { bytes, codecLabel, displaySize, secs } from "../lib/format";

  const item = $derived(ui.selected ? live.media[ui.selected] : undefined);
  const info = $derived(item?.info ?? null);
  const ov = $derived(item ? live.overview[item.id] : undefined);
  const uses = $derived(item ? (live.used.get(item.id) ?? []) : []);
  const size = $derived(item ? displaySize(item) : null);

  const analysisText = $derived.by(() => {
    if (!item) return "";
    const a = item.analysis;
    switch (a.status) {
      case "ready":
        return a.seconds ? `Done in ${Math.round(a.seconds)} s` : "Done";
      case "working":
        return `${a.step ?? "Working"} · ${Math.round(a.progress * 100)}%`;
      case "failed":
        return a.error ?? "Failed";
      case "off":
        return "Turned off";
      default:
        return "Waiting for the proxy";
    }
  });

  async function addToEnd() {
    if (!item) return;
    await live.commands([{ type: "add_clip", source: item.id }]);
  }
</script>

<section class="inspector" aria-label="Selected media">
  {#if !item}
    <div class="phead"><span>Inspector</span></div>
    <p class="hint">Pick a clip or song in the bin to see its details.</p>
  {:else}
    <div class="phead">
      <span>Selected {item.kind === "video" ? "clip" : "song"}</span>
      {#if uses.length}<span class="who none">In use</span>{:else}<span class="who you">Unused</span>{/if}
    </div>
    <div class="ib">
      <div class="ititle">{item.name}</div>
      <div class="ifile" title={item.path}>{item.path}</div>

      <dl class="kv">
        {#if info}
          {#if item.kind === "video" && size}
            <dt>Source</dt>
            <dd>
              {size[0]} × {size[1]} · {codecLabel(info.videoCodec)}{info.bitDepth && info.bitDepth > 8
                ? ` ${info.bitDepth}-bit`
                : ""}
            </dd>
            {#if info.fps}<dt>Frame rate</dt><dd>{info.fps.toFixed(2)} fps</dd>{/if}
          {/if}
          <dt>Length</dt>
          <dd>{secs(info.duration)}</dd>
          <dt>Audio</dt>
          <dd>{info.hasAudio ? `${codecLabel(info.audioCodec)} · ${info.channels ?? "?"} ch` : "None"}</dd>
        {/if}
        <dt>File</dt>
        <dd>{bytes(item.size)}</dd>
        {#if item.kind === "video"}
          <dt>Preview</dt>
          <dd>
            {#if item.prep}
              960 × 540 proxy · {item.prep.encoder === "qsv" ? "Quick Sync" : "CPU"} · {item.prep.speed.toFixed(1)}×
            {:else}
              Not made yet
            {/if}
          </dd>
        {/if}
        <dt>Analysis</dt>
        <dd>{analysisText}</dd>
        {#if ov?.tempo}<dt>Tempo</dt><dd>{Math.round(ov.tempo)} BPM · {ov.bars} bars</dd>{/if}
        {#if ov && item.kind === "video" && item.analysis.status === "ready"}
          <dt>Speech</dt>
          <dd>{ov.speech ? `Yes · ${ov.words ?? 0} words` : "No"}</dd>
          <dt>Scenes</dt>
          <dd>{ov.scenes ?? 0}</dd>
        {/if}
        {#if uses.length}<dt>Used by</dt><dd>{uses.join(", ")}</dd>{/if}
      </dl>

      {#if item.prep?.note}<div class="quality warn">{item.prep.note}</div>{/if}
      {#if ov?.opening}<blockquote>“{ov.opening}”</blockquote>{/if}

      <div class="ibtns">
        {#if item.kind === "video"}
          <button
            class="btn sm"
            type="button"
            disabled={!info || live.busy || claude.locked || live.connection !== "live"}
            onclick={addToEnd}>Add to end of timeline</button
          >
        {/if}
        {#if item.status === "failed" || item.status === "missing" || item.analysis.status === "failed"}
          <button class="btn sm" type="button" onclick={() => live.retry(item.id)}>Retry</button>
        {/if}
      </div>
    </div>
  {/if}
</section>

<style>
  .inspector {
    padding-bottom: 12px;
    border-bottom: 1px solid var(--line);
  }
  .hint {
    padding: 0 12px;
    font-size: 0.8rem;
    color: var(--muted);
  }
  .ib {
    padding: 0 12px;
    display: grid;
    gap: 8px;
  }
  .ititle {
    font: 650 1rem/1.25 var(--display);
    overflow-wrap: anywhere;
  }
  .ifile {
    font: 0.72rem var(--mono);
    color: var(--muted);
    margin-top: -4px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    direction: rtl;
    text-align: left;
  }
  .kv {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    gap: 4px 12px;
    margin: 0;
    font-size: 0.78rem;
  }
  .kv dt {
    color: var(--muted);
  }
  .kv dd {
    margin: 0;
    font-family: var(--mono);
    font-size: 0.74rem;
    font-variant-numeric: tabular-nums;
    text-align: right;
  }
  .quality {
    font-size: 0.76rem;
    line-height: 1.45;
    padding: 7px 9px;
    border-radius: 5px;
  }
  .quality.warn {
    background: var(--warn-soft);
    color: var(--warn);
  }
  blockquote {
    margin: 0;
    font-size: 0.78rem;
    color: var(--muted);
    border-left: 2px solid var(--line);
    padding-left: 8px;
  }
  .ibtns {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
  }
</style>
