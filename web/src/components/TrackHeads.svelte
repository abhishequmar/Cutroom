<script lang="ts">
  import { CLIP_AUDIO, desk } from "../lib/desk.svelte";
  import { ui } from "../lib/ui.svelte";

  let { colors }: { colors: string[] } = $props();

  const audio = $derived(desk.audio);
  const pct = (v: number) => `${Math.round(v * 100)}%`;

  function slide(e: Event, id: string) {
    desk.dragVolume(id, Number((e.currentTarget as HTMLInputElement).value) / 100);
  }

  function remove(id: string) {
    const tr = audio?.soundtracks.find((x) => x.id === id);
    if (!tr || !desk.editable) return;
    if (ui.track === id) ui.track = null;
    const left = audio!.soundtracks.filter((x) => x.id !== id);
    void desk.send([{ type: "remove_soundtrack", track: id }], { ...audio!, soundtracks: left });
  }
</script>

{#if audio}
  <div class="hrow h-a" style="--tc: var(--audio)">
    <span class="tname"><b>A1</b>Clip audio<span class="lvl">{audio.clipAudio.mute ? "Muted" : pct(audio.clipAudio.volume)}</span></span>
    <span class="tctl">
      <button
        type="button"
        class="tbtn"
        class:on={audio.clipAudio.mute}
        aria-pressed={audio.clipAudio.mute}
        title={audio.clipAudio.mute ? "Unmute clip audio" : "Mute clip audio"}
        disabled={!desk.editable}
        onclick={() => desk.toggleMute(CLIP_AUDIO)}>M</button
      >
      <input
        type="range"
        min="0"
        max="100"
        value={Math.round(audio.clipAudio.volume * 100)}
        aria-label="Clip audio volume"
        disabled={!desk.editable}
        oninput={(e) => slide(e, CLIP_AUDIO)}
        onchange={() => desk.commitVolume(CLIP_AUDIO)}
      />
    </span>
  </div>
  {#each audio.soundtracks as tr, n (tr.id)}
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
    <div
      class="hrow h-m"
      class:tsel={ui.track === tr.id}
      style="--tc: var({colors[n % colors.length]})"
      onclick={() => (ui.track = tr.id)}
    >
      <span class="tname">
        <i class="sw"></i><b>{tr.id.toUpperCase()}</b>Music<span class="lvl"
          >{tr.mute ? "Muted" : pct(tr.volume)}{tr.duck.on ? ` · ${tr.duck.amountDb} dB` : ""}</span
        >
        <button
          type="button"
          class="tx"
          aria-label="Remove soundtrack {tr.id.toUpperCase()}"
          title={tr.items.length ? `Remove ${tr.id.toUpperCase()} and its songs` : `Remove ${tr.id.toUpperCase()}`}
          disabled={!desk.editable}
          onclick={(e) => {
            e.stopPropagation();
            remove(tr.id);
          }}>×</button
        >
      </span>
      <span class="tctl">
        <button
          type="button"
          class="tbtn"
          class:on={tr.mute}
          aria-pressed={tr.mute}
          title={tr.mute ? `Unmute ${tr.id.toUpperCase()}` : `Mute ${tr.id.toUpperCase()}`}
          disabled={!desk.editable}
          onclick={() => desk.toggleMute(tr.id)}>M</button
        >
        <button
          type="button"
          class="tbtn"
          class:on={tr.duck.on}
          aria-pressed={tr.duck.on}
          title={tr.duck.on
            ? `Lowered ${-tr.duck.amountDb} dB under speech. Click to turn off.`
            : `Lower ${tr.id.toUpperCase()} under speech`}
          disabled={!desk.editable}
          onclick={() => desk.toggleDuck(tr.id)}>Duck</button
        >
        <input
          type="range"
          min="0"
          max="100"
          value={Math.round(tr.volume * 100)}
          aria-label="{tr.id.toUpperCase()} volume"
          disabled={!desk.editable}
          oninput={(e) => slide(e, tr.id)}
          onchange={() => desk.commitVolume(tr.id)}
        />
      </span>
    </div>
  {/each}
{/if}

<style>
  .hrow {
    border-bottom: 1px solid var(--line);
    padding: 5px 8px;
    display: flex;
    flex-direction: column;
    justify-content: center;
    gap: 4px;
    font-size: 0.74rem;
    min-width: 0;
  }
  .h-a {
    height: 44px;
  }
  .h-m {
    height: 52px;
    cursor: pointer;
  }
  .h-m:last-child {
    border-bottom: 0;
  }
  .h-m.tsel {
    background: color-mix(in srgb, var(--tc) 12%, var(--panel-2));
  }
  .tname {
    display: flex;
    align-items: center;
    gap: 6px;
    font-weight: 500;
    white-space: nowrap;
    min-width: 0;
  }
  .tname b {
    font: 600 0.66rem var(--mono);
    color: var(--muted);
  }
  .lvl {
    font: 0.62rem var(--mono);
    color: var(--muted);
    font-weight: 400;
    overflow: hidden;
    text-overflow: ellipsis;
    min-width: 0;
  }
  .sw {
    width: 8px;
    height: 8px;
    border-radius: 2px;
    background: var(--tc);
    flex: none;
  }
  .tx {
    margin-left: auto;
    background: none;
    border: 0;
    color: var(--muted);
    cursor: pointer;
    font-size: 0.95rem;
    line-height: 1;
    padding: 0 2px;
  }
  .tx:hover:not(:disabled) {
    color: var(--fg);
  }
  .tctl {
    display: flex;
    align-items: center;
    gap: 4px;
    min-width: 0;
  }
  .tbtn {
    font: 600 0.6rem/1 var(--mono);
    padding: 3px 5px;
    border-radius: 3px;
    border: 1px solid var(--line);
    background: var(--panel);
    color: var(--muted);
    cursor: pointer;
    flex: none;
  }
  .tbtn.on {
    background: var(--you-soft);
    border-color: var(--you);
    color: var(--you);
  }
  .tbtn:disabled,
  .tx:disabled {
    cursor: not-allowed;
    opacity: 0.6;
  }
  input[type="range"] {
    flex: 1;
    width: 100%;
    min-width: 24px;
    height: 14px;
    margin: 0;
    accent-color: var(--tc, var(--audio));
  }
</style>
