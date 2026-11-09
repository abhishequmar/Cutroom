<script lang="ts">
  import { desk } from "../lib/desk.svelte";
  import { precise } from "../lib/format";
  import { live } from "../lib/live.svelte";
  import { marks } from "../lib/marks.svelte";
  import { clipAudible, itemEnd } from "../lib/mix";
  import { trimCommands, withSong } from "../lib/music";
  import type { MusicItem, Soundtrack } from "../lib/types";
  import { ui } from "../lib/ui.svelte";

  let { track, item }: { track: Soundtrack; item: MusicItem } = $props();

  const DUCK_STEPS = [-6, -9, -12, -18, -24];
  const len = $derived(item.out - item.in);
  const songMarks = $derived(marks.get(live.project, item.source));
  const videoEnd = $derived(live.timeline?.sequence.reduce((s, c) => s + c.out - c.in, 0) ?? 0);

  function setFade(which: "fadeIn" | "fadeOut", raw: string) {
    const v = Math.max(0, Math.round(Number(raw) * 100) / 100);
    if (!Number.isFinite(v) || !desk.editable) return;
    const other = which === "fadeIn" ? item.fadeOut : item.fadeIn;
    const value = Math.min(v, Math.max(0, Math.floor((len - other) * 100) / 100));
    if (Math.abs(value - item[which]) < 0.005) return;
    const a = desk.audio!;
    void desk.send([{ type: "trim_music", item: item.id, [which]: value }], {
      ...a,
      soundtracks: withSong(a.soundtracks, item.id, { [which]: value, setBy: "you" }),
    });
  }

  /** Cut the song off where the video ends, with a 2 s fade. */
  function endWithVideo() {
    const out = Math.round((item.in + videoEnd - item.start) * 1000) / 1000;
    if (!desk.editable || out <= item.in + 0.5) return;
    const cmds = trimCommands(item, { start: item.start, in: item.in, out });
    const fadeOut = Math.min(2, out - item.in - item.fadeIn);
    const trim = cmds.find((c) => (c as { type: string }).type === "trim_music") as Record<string, unknown> | undefined;
    if (trim) trim.fadeOut = Math.max(0, Math.floor(fadeOut * 100) / 100);
    const a = desk.audio!;
    void desk.send(cmds, { ...a, soundtracks: withSong(a.soundtracks, item.id, { out, setBy: "you" }) });
  }

  function remove() {
    if (!desk.editable) return;
    const a = desk.audio!;
    const left = a.soundtracks.map((x) => (x.id === track.id ? { ...x, items: x.items.filter((i) => i.id !== item.id) } : x));
    void desk.send([{ type: "remove_music", item: item.id }], { ...a, soundtracks: left });
    ui.song = null;
  }
</script>

<dl class="kv">
  <dt>Soundtrack</dt>
  <dd>{track.id.toUpperCase()} · {track.mute ? "muted" : `${Math.round(track.volume * 100)}%`}</dd>
  <dt>Starts</dt>
  <dd>{precise(item.start)}</dd>
  <dt>Ends</dt>
  <dd>{precise(itemEnd(item))}</dd>
  <dt>Plays</dt>
  <dd>{precise(item.in)}–{precise(item.out)} of the song</dd>
  {#if songMarks?.tempo}
    <dt>Tempo</dt>
    <dd>
      {Math.round(songMarks.tempo)} BPM{#if songMarks.bars && songMarks.bars.length > 1} · bar every {(
          (songMarks.bars[songMarks.bars.length - 1] - songMarks.bars[0]) /
          (songMarks.bars.length - 1)
        ).toFixed(2)} s{/if}
    </dd>
  {/if}
</dl>

<div class="row">
  <label>
    Fade in
    <input
      type="number"
      min="0"
      step="0.1"
      value={item.fadeIn}
      disabled={!desk.editable}
      onchange={(e) => setFade("fadeIn", e.currentTarget.value)}
    /> s
  </label>
  <label>
    Fade out
    <input
      type="number"
      min="0"
      step="0.1"
      value={item.fadeOut}
      disabled={!desk.editable}
      onchange={(e) => setFade("fadeOut", e.currentTarget.value)}
    /> s
  </label>
</div>

<div class="row">
  <label>
    Under speech
    <select
      disabled={!desk.editable}
      value={track.duck.on ? String(track.duck.amountDb) : "off"}
      onchange={(e) => {
        const v = e.currentTarget.value;
        if (v === "off") {
          if (track.duck.on) desk.toggleDuck(track.id);
        } else desk.setDuckAmount(track.id, Number(v));
      }}
    >
      <option value="off">Don't duck</option>
      {#each DUCK_STEPS as db (db)}<option value={String(db)}>Duck {db} dB</option>{/each}
      {#if track.duck.on && !DUCK_STEPS.includes(track.duck.amountDb)}
        <option value={String(track.duck.amountDb)}>Duck {track.duck.amountDb} dB</option>
      {/if}
    </select>
  </label>
</div>
{#if track.duck.on && desk.audio && !clipAudible(desk.audio.clipAudio)}
  <div class="quality warn">Clip audio is muted, so {track.id.toUpperCase()} doesn't duck. Nobody is heard speaking.</div>
{/if}
{#if itemEnd(item) > videoEnd + 0.01 && videoEnd > 0}
  <div class="quality warn">
    Runs {precise(itemEnd(item) - videoEnd)} past the end of the video. The export fades it out over the last 2 s.
  </div>
{/if}

<div class="ibtns">
  {#if itemEnd(item) > videoEnd + 0.01 && videoEnd > item.start + 0.5}
    <button class="btn sm" type="button" disabled={!desk.editable} onclick={endWithVideo}>End with the video</button>
  {/if}
  <button class="btn sm" type="button" disabled={!desk.editable} onclick={remove}>Remove from {track.id.toUpperCase()}</button>
</div>

<style>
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
  .row {
    display: flex;
    gap: 10px;
    flex-wrap: wrap;
    font-size: 0.76rem;
    color: var(--muted);
  }
  label {
    display: flex;
    align-items: center;
    gap: 5px;
  }
  input[type="number"] {
    width: 4.5em;
    font: 0.74rem var(--mono);
    padding: 2px 4px;
    background: var(--panel);
    color: var(--fg);
    border: 1px solid var(--line);
    border-radius: 4px;
  }
  select {
    font: 0.74rem var(--mono);
    padding: 2px 4px;
    background: var(--panel);
    color: var(--fg);
    border: 1px solid var(--line);
    border-radius: 4px;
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
  .ibtns {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
  }
</style>
