<script lang="ts">
  import { live } from "../lib/live.svelte";
  import { ui } from "../lib/ui.svelte";
  import { duration, musicEnd, secs } from "../lib/format";
  import { player } from "../lib/player/player.svelte";

  const COLORS = ["--m1", "--m2", "--m3", "--m4"];

  let width = $state(600);

  const t = $derived(live.timeline);
  const total = $derived(t ? duration(t) : 0);
  const span = $derived(t ? Math.max(total, musicEnd(t)) + 1 : 10);
  // Fit the whole edit across the lane; zoom and scrolling come with the editable timeline.
  const pps = $derived(Math.max(4, (width - 2) / span));
  const step = $derived(pps * 5 < 44 ? (pps * 10 < 44 ? 30 : 10) : 5);
  const ticks = $derived(Array.from({ length: Math.floor(span / step) + 1 }, (_, i) => i * step));

  let inner = $state<HTMLDivElement>();

  // Seek where you click on the ruler or an empty part of a lane.
  function seekAt(e: MouseEvent) {
    if (!inner) return;
    const x = e.clientX - inner.getBoundingClientRect().left;
    player.seek(x / pps);
  }

  function seekKey(e: KeyboardEvent) {
    const step = e.shiftKey ? 5 : 1;
    if (e.key === "ArrowLeft") player.seek(player.time - step);
    else if (e.key === "ArrowRight") player.seek(player.time + step);
    else return;
    e.preventDefault();
    e.stopPropagation();
  }

  const name = (source: string) => live.media[source]?.name ?? source;
  const tracks = $derived(t?.audio.soundtracks ?? []);
  const countLine = $derived(
    t
      ? `${t.sequence.length} ${t.sequence.length === 1 ? "clip" : "clips"} · ${secs(total)} · ${tracks.length} ${
          tracks.length === 1 ? "soundtrack" : "soundtracks"
        }`
      : "",
  );
</script>

<section class="tl" aria-label="Timeline">
  <div class="tlbar">
    <div class="phead inline">Timeline&nbsp;<span class="count">{countLine}</span></div>
  </div>

  {#if !t}
    <p class="hint">Open or create a project to see its timeline.</p>
  {:else}
    <div class="tlgrid">
      <div class="heads">
        <div class="hrow h-ruler"></div>
        <div class="hrow h-v"><span class="tname"><b>V1</b>Video</span></div>
        <div class="hrow h-a" style="--tc: var(--audio)">
          <span class="tname"><b>A1</b>Clip audio</span>
          <span class="mix">{t.audio.clipAudio.mute ? "Muted" : `${Math.round(t.audio.clipAudio.volume * 100)}%`}</span>
        </div>
        {#each tracks as tr, n (tr.id)}
          <div class="hrow h-m" style="--tc: var({COLORS[n % 4]})">
            <span class="tname"><i class="sw"></i><b>{tr.id.toUpperCase()}</b>Music</span>
            <span class="mix">
              {tr.mute ? "Muted" : `${Math.round(tr.volume * 100)}%`}{tr.duck.on ? ` · duck ${tr.duck.amountDb} dB` : ""}
            </span>
          </div>
        {/each}
      </div>

      <div class="tlscroll" bind:clientWidth={width}>
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <div class="tlinner" style="width: {span * pps}px" bind:this={inner} onclick={(e) => {
          if (!(e.target as HTMLElement).closest(".card, .mitem")) seekAt(e);
        }}>
          <div
            class="ruler"
            role="slider"
            tabindex="0"
            aria-label="Playhead"
            aria-valuemin={0}
            aria-valuemax={Math.round(total * 100) / 100}
            aria-valuenow={Math.round(player.time * 100) / 100}
            aria-valuetext={secs(player.time)}
            onkeydown={seekKey}
          >
            {#each ticks as s (s)}<span class="tick" style="left: {s * pps}px">{secs(s)}</span>{/each}
          </div>

          <div class="lane">
            {#if t.sequence.length === 0}
              <span class="mempty">No clips yet. Ask Claude for a first cut, or add a clip from the bin.</span>
            {/if}
            {#each t.sequence as c (c.id)}
              {@const m = live.media[c.source]}
              {@const framed = c.crop.w < 0.999 || c.crop.h < 0.999}
              <button
                type="button"
                class="card"
                class:sel={ui.selected === c.source}
                style="width: {(c.out - c.in) * pps}px"
                title="{c.id} · {name(c.source)} · {secs(c.out - c.in)}"
                onclick={() => {
                  ui.selected = c.source;
                  const start = t.sequence.slice(0, t.sequence.indexOf(c)).reduce((sum, x) => sum + x.out - x.in, 0);
                  player.seek(start);
                }}
              >
                <span class="cin" style={m?.files.thumb ? `background-image: url("${m.files.thumb}")` : ""}>
                  <span class="tags">
                    {#if framed}<span class="tag">Framed</span>{/if}
                    {#if c.setBy === "you"}<span class="tag you">You</span>{/if}
                    {#if c.setBy === "claude"}<span class="tag claude">Claude</span>{/if}
                  </span>
                  <span class="cl">{name(c.source)}</span>
                  <span class="cd">{c.id} · {secs(c.out - c.in)}</span>
                </span>
              </button>
            {/each}
          </div>

          <div class="alane" class:muted={t.audio.clipAudio.mute}>
            {#each t.sequence as c (c.id)}
              <div class="ablk" style="width: {(c.out - c.in) * pps}px">
                <div class:speech={c.speech}>{c.speech ? "Speech" : ""}</div>
              </div>
            {/each}
          </div>

          {#each tracks as tr, n (tr.id)}
            <div class="mlane" class:muted={tr.mute} style="--tc: var({COLORS[n % 4]})">
              {#if tr.items.length === 0}<span class="mempty">Empty soundtrack</span>{/if}
              {#each tr.items as it (it.id)}
                {@const end = it.start + it.out - it.in}
                <button
                  type="button"
                  class="mitem"
                  class:sel={ui.selected === it.source}
                  style="left: {it.start * pps}px; width: {(it.out - it.in) * pps}px"
                  title="{it.id} · {name(it.source)} · {secs(it.start)}–{secs(end)}"
                  onclick={() => (ui.selected = it.source)}
                >
                  {#if end > total + 0.01}
                    <span class="past" style="left: {(Math.max(total, it.start) - it.start) * pps}px"></span>
                  {/if}
                  <span class="mname">{name(it.source)}</span>
                  <span class="mmeta">{it.id} · {secs(it.out - it.in)}</span>
                </button>
              {/each}
            </div>
          {/each}

          <div class="endline" style="left: {total * pps}px"><span>END</span></div>
          <div class="playhead" style="transform: translateX({player.time * pps}px)"></div>
        </div>
      </div>
    </div>
    <p class="hint">
      The timeline follows every edit live. Click the ruler to move the playhead. Space plays and pauses, ← → step a frame (Shift for a second), ↑ ↓ jump between cuts.
    </p>
  {/if}
</section>

<style>
  .tl {
    grid-area: tl;
    border-top: 1px solid var(--line);
    min-width: 0;
    padding: 10px 12px 12px;
    background: var(--panel-2);
  }
  .tlbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
    margin-bottom: 8px;
  }
  .phead.inline {
    padding: 0;
    justify-content: flex-start;
  }
  .hint {
    font-size: 0.74rem;
    color: var(--muted);
    margin-top: 8px;
    max-width: 100ch;
  }
  .tlgrid {
    display: grid;
    grid-template-columns: 156px minmax(0, 1fr);
    border: 1px solid var(--line);
    border-radius: 6px;
    background: var(--panel);
    overflow: hidden;
  }
  .heads {
    border-right: 1px solid var(--line);
    background: var(--panel-2);
    min-width: 0;
  }
  .hrow {
    border-bottom: 1px solid var(--line);
    padding: 5px 8px;
    display: flex;
    flex-direction: column;
    justify-content: center;
    gap: 2px;
    font-size: 0.74rem;
    min-width: 0;
  }
  .h-ruler {
    height: 22px;
    padding: 0;
  }
  .h-v {
    height: 78px;
  }
  .h-a {
    height: 44px;
  }
  .h-m {
    height: 52px;
  }
  .h-m:last-child {
    border-bottom: 0;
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
  .sw {
    width: 8px;
    height: 8px;
    border-radius: 2px;
    background: var(--tc);
    flex: none;
  }
  .mix {
    font: 0.64rem var(--mono);
    color: var(--muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .tlscroll {
    overflow: hidden;
    min-width: 0;
  }
  .tlinner {
    position: relative;
    min-width: 100%;
  }
  .tlinner {
    cursor: text;
  }
  .ruler {
    cursor: pointer;
    position: relative;
    height: 22px;
    border-bottom: 1px solid var(--line);
  }
  .tick {
    position: absolute;
    top: 0;
    height: 100%;
    border-left: 1px solid var(--line);
    padding-left: 4px;
    font: 0.62rem/22px var(--mono);
    color: var(--muted);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .lane {
    position: relative;
    display: flex;
    height: 78px;
    padding-block: 6px;
    border-bottom: 1px solid var(--line);
  }
  .card {
    flex: none;
    height: 100%;
    padding: 0 1px;
    border: 0;
    background: none;
    cursor: pointer;
    text-align: left;
  }
  .cin {
    display: block;
    height: 100%;
    border-radius: 5px;
    position: relative;
    overflow: hidden;
    border: 1px solid rgba(0, 0, 0, 0.35);
    background: var(--stage) center / cover no-repeat;
  }
  .cin::after {
    content: "";
    position: absolute;
    inset: 0;
    background: linear-gradient(180deg, transparent 35%, rgba(0, 0, 0, 0.72));
  }
  .cl {
    position: absolute;
    left: 7px;
    right: 7px;
    bottom: 17px;
    z-index: 1;
    font-size: 0.72rem;
    font-weight: 600;
    color: #fff;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .cd {
    position: absolute;
    left: 7px;
    right: 7px;
    bottom: 4px;
    z-index: 1;
    font: 0.62rem var(--mono);
    color: rgba(255, 255, 255, 0.8);
    white-space: nowrap;
    overflow: hidden;
  }
  .tags {
    position: absolute;
    right: 5px;
    top: 5px;
    z-index: 1;
    display: flex;
    gap: 3px;
  }
  .tag {
    font: 600 0.56rem/1 var(--mono);
    letter-spacing: 0.05em;
    text-transform: uppercase;
    padding: 3px 4px;
    border-radius: 2px;
    background: rgba(5, 6, 10, 0.75);
    color: #e7e9ee;
  }
  .tag.you {
    background: var(--you);
    color: #16110a;
  }
  .tag.claude {
    background: var(--claude);
    color: #06201e;
  }
  .card.sel .cin {
    outline: 2px solid var(--playhead);
    outline-offset: -2px;
  }
  .alane {
    position: relative;
    display: flex;
    height: 44px;
    padding-block: 5px;
    border-bottom: 1px solid var(--line);
  }
  .ablk {
    flex: none;
    height: 100%;
    padding: 0 1px;
  }
  .ablk > div {
    height: 100%;
    border-radius: 4px;
    color: var(--audio);
    background: color-mix(in srgb, var(--audio) 12%, transparent);
    font: 0.58rem/32px var(--mono);
    padding-left: 6px;
    overflow: hidden;
    white-space: nowrap;
  }
  .ablk > div.speech {
    background: color-mix(in srgb, var(--audio) 28%, transparent);
  }
  .muted {
    opacity: 0.38;
  }
  .mlane {
    position: relative;
    height: 52px;
    border-bottom: 1px solid var(--line);
  }
  .mlane:last-of-type {
    border-bottom: 0;
  }
  .mitem {
    position: absolute;
    top: 5px;
    bottom: 5px;
    border-radius: 4px;
    overflow: hidden;
    cursor: pointer;
    padding: 0;
    text-align: left;
    color: var(--tc);
    background: color-mix(in srgb, var(--tc) 18%, var(--panel));
    border: 1px solid color-mix(in srgb, var(--tc) 55%, transparent);
  }
  .mitem.sel {
    outline: 2px solid var(--playhead);
    outline-offset: -2px;
  }
  .mname {
    position: absolute;
    left: 6px;
    top: 2px;
    right: 6px;
    z-index: 1;
    font-size: 0.7rem;
    font-weight: 600;
    color: var(--fg);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .mmeta {
    position: absolute;
    left: 6px;
    bottom: 1px;
    z-index: 1;
    font: 0.58rem var(--mono);
    color: var(--muted);
    white-space: nowrap;
  }
  .past {
    position: absolute;
    top: 0;
    bottom: 0;
    right: 0;
    pointer-events: none;
    background: repeating-linear-gradient(
      45deg,
      color-mix(in srgb, var(--warn) 32%, transparent) 0 3px,
      transparent 3px 7px
    );
  }
  .mempty {
    position: absolute;
    left: 10px;
    top: 50%;
    transform: translateY(-50%);
    font-size: 0.74rem;
    color: var(--muted);
    white-space: nowrap;
  }
  .playhead {
    position: absolute;
    left: 0;
    top: 0;
    bottom: 0;
    width: 2px;
    margin-left: -1px;
    background: var(--playhead);
    pointer-events: none;
    z-index: 4;
    will-change: transform;
  }
  .playhead::before {
    content: "";
    position: absolute;
    top: 0;
    left: -5px;
    border: 6px solid transparent;
    border-top-color: var(--playhead);
  }
  .endline {
    position: absolute;
    top: 0;
    bottom: 0;
    border-left: 1px dashed var(--muted);
    pointer-events: none;
    z-index: 3;
  }
  .endline span {
    position: absolute;
    top: 4px;
    left: 3px;
    font: 600 0.58rem var(--mono);
    letter-spacing: 0.06em;
    color: var(--muted);
    background: var(--panel);
    padding: 1px 3px;
  }
  @media (max-width: 560px) {
    .tlgrid {
      grid-template-columns: 116px minmax(0, 1fr);
    }
    .hrow {
      padding: 4px 6px;
    }
  }
</style>
