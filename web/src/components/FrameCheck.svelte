<script lang="ts">
  /** The full-resolution still pulled from the original, with the crop applied, and what it says about sharpness. */
  import { secs } from "../lib/format";
  import { frameBox } from "../lib/framebox.svelte";

  let dialog: HTMLDialogElement;
  const check = $derived(frameBox.check);

  $effect(() => {
    if (check && !dialog.open) dialog.showModal();
    else if (!check && dialog.open) dialog.close();
  });
</script>

<dialog bind:this={dialog} onclose={() => frameBox.closeCheck()} aria-labelledby="still-title">
  {#if check}
    <div class="head">
      <h2 id="still-title">Full-res frame · {check.name} ({check.clip})</h2>
      <button class="btn sm" type="button" onclick={() => frameBox.closeCheck()}>Close</button>
    </div>
    <div class="body">
      <img src={check.viewUrl} alt="The frame of {check.clip} at {secs(check.at)}, from the original" />
      <div class="quality" class:warn={!!check.warning} class:ok={!check.warning}>{check.warning ?? check.sharpness}</div>
      <dl class="kv">
        <dt>At</dt>
        <dd>{secs(check.at)} into the clip · {secs(check.sourceTime)} in the source</dd>
        <dt>Original</dt>
        <dd>{check.sourceSize[0]} × {check.sourceSize[1]}</dd>
        <dt>Frame</dt>
        <dd>{check.cropPixels[0]} × {check.cropPixels[1]} px → {check.outputSize[0]} × {check.outputSize[1]} ({check.scale.toFixed(2)}×)</dd>
      </dl>
      <p class="hint">
        <a href={check.url} target="_blank" rel="noopener">Open at full size</a> · saved as <code title={check.path}>{check.path}</code>
      </p>
    </div>
  {/if}
</dialog>

<style>
  dialog {
    width: min(960px, calc(100vw - 32px));
    max-height: calc(100vh - 32px);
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
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    padding: 12px 14px;
    border-bottom: 1px solid var(--line);
  }
  h2 {
    margin: 0;
    font: 650 0.95rem/1.3 var(--display);
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .body {
    padding: 12px 14px 14px;
    display: grid;
    gap: 10px;
    overflow: auto;
  }
  img {
    display: block;
    max-width: 100%;
    max-height: 60vh;
    margin: 0 auto;
    background: var(--stage);
    border-radius: 4px;
  }
  .quality {
    font-size: 0.8rem;
    line-height: 1.45;
    padding: 7px 9px;
    border-radius: 5px;
  }
  .quality.warn {
    background: var(--warn-soft);
    color: var(--warn);
  }
  .quality.ok {
    background: var(--ok-soft);
    color: var(--ok);
  }
  .kv {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    gap: 4px 12px;
    margin: 0;
    font-size: 0.8rem;
  }
  .kv dt {
    color: var(--muted);
  }
  .kv dd {
    margin: 0;
    font-family: var(--mono);
    font-size: 0.76rem;
    font-variant-numeric: tabular-nums;
  }
  .hint {
    font-size: 0.76rem;
    color: var(--muted);
    overflow-wrap: anywhere;
  }
  a {
    color: var(--you);
  }
  code {
    font-family: var(--mono);
    font-size: 0.72rem;
  }
</style>
