<script lang="ts">
  import { claude } from "../lib/claude.svelte";
  import { live } from "../lib/live.svelte";
  import { ui } from "../lib/ui.svelte";
  import { bytes, codecLabel, displaySize, secs } from "../lib/format";
  import { fullCrop, matchesShape, sameCrop, sharpness } from "../lib/frame";
  import { frameBox } from "../lib/framebox.svelte";
  import { player } from "../lib/player/player.svelte";
  import { segments } from "../lib/player/segments";
  import { desk } from "../lib/desk.svelte";
  import { MAX_SOUNDTRACKS, placeCommands } from "../lib/music";
  import {
    clipLength,
    retimed,
    SLIDER_STEPS,
    sliderToSpeed,
    smoothSlowMo,
    SPEED_STEPS,
    speedLabel,
    speedOf,
    speedToSlider,
  } from "../lib/speed";
  import SongPanel from "./SongPanel.svelte";

  const item = $derived(ui.selected ? live.media[ui.selected] : undefined);
  const info = $derived(item?.info ?? null);
  const ov = $derived(item ? live.overview[item.id] : undefined);
  const uses = $derived(item ? (live.used.get(item.id) ?? []) : []);
  const size = $derived(item ? displaySize(item) : null);

  // The clip picked on the timeline (or framed in the viewer), with its frame.
  const clip = $derived(ui.clip ? live.timeline?.sequence.find((c) => c.id === ui.clip) : undefined);
  const fmt = $derived(live.timeline?.format);
  const crop = $derived(clip ? frameBox.cropOf(clip) : null);
  const sharp = $derived(crop && size && fmt ? sharpness(size, crop, fmt) : null);
  const editable = $derived(live.connection === "live" && !claude.locked && !live.busy);
  const isFull = $derived(!!(crop && size && fmt && sameCrop(crop, fullCrop(size, [fmt.width, fmt.height]))));
  const shapeOk = $derived(!crop || !size || !fmt || matchesShape(size, crop, [fmt.width, fmt.height]));
  const pct = (x: number) => `${Math.round(x * 100)}%`;

  // Speed of the picked clip. "Smooth" plays every source frame once at the sequence rate.
  const speed = $derived(clip ? speedOf(clip) : 1);
  const smooth = $derived(clip && fmt ? smoothSlowMo(live.media[clip.source]?.info?.fps, fmt.fps) : null);
  const speedSteps = $derived(
    [...new Set([...SPEED_STEPS, ...(smooth ? [smooth] : [])])].sort((a, b) => a - b),
  );

  // The slider's speed while you drag it, until the edit it sends lands.
  let draft = $state<number | null>(null);
  const shown = $derived(draft ?? speed);
  $effect(() => {
    void clip?.id;
    draft = null;
  });

  async function setSpeed(s: number) {
    if (!clip || Math.abs(s - speed) < 1e-6) return;
    await live.commands([{ type: "set_speed", clip: clip.id, speed: s }]);
  }

  async function commitSlider() {
    if (draft === null) return;
    await setSpeed(draft);
    draft = null;
  }

  function resetFrame() {
    if (!clip || !size || !fmt) return;
    void frameBox.commit(clip, fullCrop(size, [fmt.width, fmt.height]));
  }

  function checkFrame() {
    if (!clip) return;
    // The frame under the playhead when it is on this clip, else the clip's middle.
    const seg = segments(live.timeline).find((s) => s.id === clip.id);
    const inside = seg && player.time >= seg.start && player.time < seg.end;
    void frameBox.checkFrame(clip.id, inside ? player.time - seg.start : undefined);
  }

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

  // The song picked on the timeline, and its soundtrack.
  const song = $derived.by(() => {
    if (!ui.song) return null;
    for (const track of desk.audio?.soundtracks ?? []) {
      const it = track.items.find((i) => i.id === ui.song);
      if (it) return { track, item: it };
    }
    return null;
  });

  // Where "Place at playhead" puts a song: the picked soundtrack, else the first, else a new one.
  const placeTrack = $derived.by(() => {
    const tracks = desk.audio?.soundtracks ?? [];
    return tracks.find((tr) => tr.id === ui.track) ?? tracks[0] ?? null;
  });
  const canPlace = $derived(
    !!info && desk.editable && !live.busy && (!!placeTrack || (desk.audio?.soundtracks.length ?? 0) < MAX_SOUNDTRACKS),
  );

  async function placeSong() {
    const t = live.timeline;
    if (!item || !info || !t || !desk.audio) return;
    const plan = placeCommands({ ...t, audio: desk.audio }, item.id, info.duration, placeTrack?.id ?? null, player.time);
    if (!plan) return;
    const result = await desk.send(plan.commands);
    const id = result?.created.find((c) => c.startsWith("i"));
    if (id) ui.pickSong(id, item.id, plan.track);
  }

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
      {#if song}
        <span>Selected song · {song.item.id}</span>
        {#if song.item.setBy === "you"}<span class="who you">Set by you</span>
        {:else if song.item.setBy === "claude"}<span class="who claude">Set by Claude</span>
        {:else}<span class="who none">Untouched</span>{/if}
      {:else if clip}
        <span>Selected clip · {clip.id}</span>
        {#if clip.setBy === "you"}<span class="who you">Set by you</span>
        {:else if clip.setBy === "claude"}<span class="who claude">Set by Claude</span>
        {:else}<span class="who none">Untouched</span>{/if}
      {:else}
        <span>Selected {item.kind === "video" ? "clip" : "song"}</span>
        {#if uses.length}<span class="who none">In use</span>{:else}<span class="who you">Unused</span>{/if}
      {/if}
    </div>
    <div class="ib">
      <div class="ititle">{item.name}</div>
      <div class="ifile" title={item.path}>{item.path}</div>

      {#if song}
        <SongPanel track={song.track} item={song.item} />
        <div class="sep" role="separator"></div>
      {/if}

      {#if clip && crop && fmt}
        <dl class="kv">
          <dt>Frame</dt>
          <dd>
            {#if isFull}Largest {fmt.aspect}<br />{/if}x {pct(crop.x)} · y {pct(crop.y)}<br />w {pct(crop.w)} · h {pct(crop.h)}
          </dd>
          {#if sharp}<dt>Frame in source</dt><dd>{sharp.pixels[0]} × {sharp.pixels[1]} px</dd>{/if}
          <dt>Export</dt>
          <dd>{fmt.width} × {fmt.height} · {fmt.aspect}</dd>
        </dl>
        {#if !shapeOk}
          <div class="quality warn">This frame isn't {fmt.aspect}, so the export shows it with bars. Drag a corner or reset it to fill the frame.</div>
        {:else if sharp?.soft}
          <div class="quality warn">
            Enlarged {sharp.scale.toFixed(2)}× at export, so it may look soft. Check a full-res frame before rendering.
          </div>
        {:else if sharp && sharp.scale <= 1.001}
          <div class="quality ok">Sharp. The frame holds {(1 / sharp.scale).toFixed(2)}× the pixels the export needs.</div>
        {:else if sharp}
          <div class="quality ok">Enlarged {sharp.scale.toFixed(2)}× at export, little enough to stay sharp.</div>
        {/if}
        <div class="speedrow" role="group" aria-label="Speed">
          <span class="slabel">Speed</span>
          {#each speedSteps as s (s)}
            <button
              class="btn sm chip"
              class:on={Math.abs(s - shown) < 1e-6}
              type="button"
              disabled={!editable}
              title={s === smooth ? "Smooth slow motion: every frame of the shot, once" : undefined}
              onclick={() => setSpeed(s)}>{speedLabel(s)}{#if s === smooth}&nbsp;✦{/if}</button
            >
          {/each}
        </div>
        <div class="sliderrow">
          <input
            type="range"
            min="0"
            max={SLIDER_STEPS}
            value={speedToSlider(shown)}
            aria-label="Clip speed"
            aria-valuetext={speedLabel(shown)}
            disabled={!editable}
            oninput={(e) => (draft = sliderToSpeed(Number(e.currentTarget.value), speedSteps))}
            onchange={commitSlider}
          />
          <span class="sval">{speedLabel(shown)}</span>
        </div>
        {#if retimed({ speed: shown })}
          <div class="quality ok">
            {shown < 1 ? "Slow motion" : "Fast motion"} · {(clip.out - clip.in).toFixed(2)} s of the shot plays over {clipLength({
              ...clip,
              speed: shown,
            }).toFixed(2)} s, without its own sound.
          </div>
        {:else if smooth}
          <div class="hintline">Shot at {live.media[clip.source]?.info?.fps?.toFixed(0)} fps: {speedLabel(smooth)} ✦ gives smooth slow motion.</div>
        {/if}
        <div class="ibtns">
          <button class="btn sm" type="button" disabled={!editable || !size || isFull} onclick={resetFrame}>Reset frame</button>
          <button class="btn sm" type="button" disabled={!!frameBox.checking || live.connection !== "live"} onclick={checkFrame}
            >{frameBox.checking === clip.id ? "Pulling a still…" : "Check full-res frame"}</button
          >
        </div>
        <div class="sep" role="separator"></div>
      {/if}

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
        {#if ov?.tempo && !song}<dt>Tempo</dt><dd>{Math.round(ov.tempo)} BPM · {ov.bars} bars</dd>{/if}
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
        {:else if live.timeline}
          <button class="btn sm" type="button" disabled={!canPlace} onclick={placeSong}
            >Place at playhead on {placeTrack ? placeTrack.id.toUpperCase() : "a new soundtrack"}</button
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
  .quality.ok {
    background: var(--ok-soft);
    color: var(--ok);
  }
  .sep {
    border-top: 1px solid var(--line);
    margin: 2px 0;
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
  .speedrow {
    display: flex;
    align-items: center;
    gap: 4px;
    flex-wrap: wrap;
  }
  .slabel {
    font-size: 0.78rem;
    color: var(--muted);
    margin-right: 4px;
  }
  .chip {
    padding-inline: 6px;
    font-family: var(--mono);
    font-variant-numeric: tabular-nums;
  }
  .chip.on {
    outline: 2px solid var(--playhead);
    outline-offset: -2px;
  }
  .sliderrow {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-top: -2px;
  }
  .sliderrow input[type="range"] {
    flex: 1;
    min-width: 0;
    height: 14px;
    margin: 0;
    accent-color: var(--playhead);
  }
  .sval {
    min-width: 3.6em;
    text-align: right;
    font: 0.74rem var(--mono);
    font-variant-numeric: tabular-nums;
  }
  .hintline {
    font-size: 0.74rem;
    color: var(--muted);
  }
</style>
