<script lang="ts">
  import { onMount, untrack } from "svelte";
  import { claude } from "../lib/claude.svelte";
  import { desk } from "../lib/desk.svelte";
  import { itemEnd } from "../lib/mix";
  import { live } from "../lib/live.svelte";
  import { ui } from "../lib/ui.svelte";
  import { displaySize, timecode } from "../lib/format";
  import { frameLayout, outputLayout, sharpness, type Rect } from "../lib/frame";
  import { frameBox } from "../lib/framebox.svelte";
  import { player } from "../lib/player/player.svelte";
  import { cuts, indexAt, segments, total } from "../lib/player/segments";
  import type { Crop } from "../lib/types";
  import CropBox from "./CropBox.svelte";

  const ASPECTS = ["16:9", "9:16", "1:1", "4:5"] as const;
  const PROXY = [960, 540] as const;

  let a: HTMLVideoElement;
  let b: HTMLVideoElement;

  const segs = $derived(segments(live.timeline));
  const end = $derived(total(segs));
  const fps = $derived(live.timeline?.format.fps ?? 25);
  const current = $derived(segs[indexAt(segs, Math.min(player.time, Math.max(0, end - 1e-6)))]);
  const currentMedia = $derived(current ? live.media[current.source] : undefined);
  // With nothing on the timeline, show what you picked in the bin.
  const picked = $derived(ui.selected ? live.media[ui.selected] : undefined);
  const still = $derived(segs.length === 0 && picked?.kind === "video" ? picked : undefined);
  const size = $derived.by(() => {
    const m = currentMedia ?? still;
    return m ? displaySize(m) : null;
  });

  // The frame box works on the clip under the playhead.
  const clip = $derived(current ? live.timeline?.sequence.find((c) => c.id === current.id) : undefined);
  const fmt = $derived(live.timeline?.format);
  const out = $derived<[number, number]>(fmt ? [fmt.width, fmt.height] : [3840, 2160]);
  const crop = $derived(clip ? frameBox.cropOf(clip) : null);
  const output = $derived(frameBox.view === "output");
  const editable = $derived(live.connection === "live" && !claude.locked && !live.busy);
  const sharp = $derived(crop && size && fmt ? sharpness(size, crop, fmt) : null);
  const proxySize = $derived(size && size[1] > size[0] ? [PROXY[1], PROXY[0]] : PROXY);

  let sw = $state(0);
  let sh = $state(0);
  const layout = $derived.by(() => {
    const whole = { left: 0, top: 0, width: sw, height: sh };
    if (!size || !sw || !sh) return { win: whole, pic: whole };
    if (output && crop) return outputLayout(sw, sh, size, crop, out);
    return frameLayout(sw, sh, size);
  });
  const box = (r: Rect) => `left:${r.left}px;top:${r.top}px;width:${r.width}px;height:${r.height}px`;

  function cropDrag(c: Crop) {
    if (!clip) return;
    if (ui.clip !== clip.id) ui.pickClip(clip.id, clip.source);
    frameBox.drag(clip.id, c);
  }

  function cropDone(c: Crop | null) {
    const id = frameBox.draft?.clip;
    // Look the clip up again: the timeline may have moved on during the drag.
    const target = id ? live.timeline?.sequence.find((x) => x.id === id) : undefined;
    if (c && target) void frameBox.commit(target, c);
    else frameBox.cancel();
  }

  onMount(() => {
    const detach = player.attach(a, b);
    if (import.meta.env.DEV || new URLSearchParams(location.search).has("debug")) {
      (window as unknown as { cutroomPlayer: typeof player }).cutroomPlayer = player;
    }
    return detach;
  });

  // Edits (from you or Claude) and newly made proxies re-place the picture; mix changes apply live.
  $effect(() => {
    void live.timeline;
    void live.media;
    untrack(() => player.sync());
  });
  $effect(() => {
    void desk.audio?.clipAudio;
    untrack(() => player.applyMix());
  });

  /** Songs under the playhead, for the transport line. */
  const music = $derived.by(() => {
    const t = player.time;
    const names: string[] = [];
    for (const tr of desk.audio?.soundtracks ?? []) {
      if (tr.mute) continue;
      const it = tr.items.find((i) => t >= i.start && t < itemEnd(i));
      if (it) names.push(`${tr.id.toUpperCase()} ${live.media[it.source]?.name ?? it.source}`);
    }
    return names.join(" · ");
  });

  function jumpCut(dir: -1 | 1) {
    const points = cuts(segs);
    const t = player.time;
    const target = dir > 0 ? points.find((p) => p > t + 1e-3) : [...points].reverse().find((p) => p < t - 0.05);
    player.seek(target ?? (dir > 0 ? end : 0));
  }

  function onKey(e: KeyboardEvent) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
    const el = e.target as HTMLElement | null;
    if (el?.closest("input, select, textarea, dialog, [contenteditable]")) return;
    // Let Space and Enter press a focused button instead.
    if ((e.key === " " || e.key === "Enter") && el?.closest("button")) return;
    switch (e.key) {
      case " ":
      case "k":
        player.toggle();
        break;
      case "ArrowLeft":
        player.step(e.shiftKey ? -fps : -1);
        break;
      case "ArrowRight":
        player.step(e.shiftKey ? fps : 1);
        break;
      case "ArrowUp":
        jumpCut(-1);
        break;
      case "ArrowDown":
        jumpCut(1);
        break;
      case "Home":
        player.seek(0);
        break;
      case "End":
        player.seek(end);
        break;
      default:
        return;
    }
    e.preventDefault();
  }
</script>

<svelte:window onkeydown={onKey} />

<section class="viewer" aria-label="Preview">
  <div class="vbar">
    <div class="seg" role="group" aria-label="Viewer mode">
      <button type="button" class:on={!output} aria-pressed={!output} title="The whole shot, with its frame" onclick={() => (frameBox.view = "frame")}
        >Frame</button
      >
      <button type="button" class:on={output} aria-pressed={output} title="What the export shows" onclick={() => (frameBox.view = "output")}
        >Output</button
      >
    </div>
    <span class="title">{currentMedia?.name ?? still?.name ?? "Preview"}</span>
    <div class="fmt">
      <span class="seg-label">Format</span>
      <div class="seg" role="group" aria-label="Sequence format">
        {#each ASPECTS as asp (asp)}
          <button
            type="button"
            class:on={fmt?.aspect === asp}
            aria-pressed={fmt?.aspect === asp}
            disabled={!fmt || !editable}
            title={claude.locked ? "Claude is editing" : `Make the sequence ${asp}. Every frame follows the new shape.`}
            onclick={() => frameBox.setFormat(asp)}>{asp}</button
          >
        {/each}
      </div>
    </div>
  </div>

  <div class="stage" class:output bind:clientWidth={sw} bind:clientHeight={sh}>
    <!-- win: what is visible (the output frame in Output view); pic: the whole shot, placed inside it. -->
    <div class="win" style={box(layout.win)}>
      <div class="pic" style={box(layout.pic)}>
        <!-- Two elements: one on screen, one waiting on the next clip's first frame. -->
        <video bind:this={a} class:on={player.shown === 0 && segs.length > 0} preload="auto" playsinline disablepictureinpicture></video>
        <video bind:this={b} class:on={player.shown === 1 && segs.length > 0} preload="auto" playsinline disablepictureinpicture></video>
        {#if segs.length > 0 && player.noProxy}
          {#if currentMedia?.files.thumb}<img src={currentMedia.files.thumb} alt="" />{/if}
        {:else if still?.files.thumb}
          <img src={still.files.thumb} alt="" />
        {/if}
        {#if !output && crop && size}
          <CropBox {crop} {size} {out} {editable} flash={!!clip && claude.flash.has(clip.id)} ondrag={cropDrag} ondone={cropDone} />
        {/if}
      </div>
    </div>

    {#if segs.length > 0 && player.noProxy}
      <p class="msg small">The preview for this clip is still being made.</p>
    {:else if still?.files.thumb}
      <p class="msg small">Still from the original. Add clips to the timeline to play them.</p>
    {:else if segs.length === 0}
      <p class="msg">Import footage, then add clips to the timeline to play them here.</p>
    {/if}

    {#if output && fmt}
      <span class="badge">OUTPUT {fmt.width}×{fmt.height}</span>
    {:else}
      <span class="badge">PROXY {proxySize[0]}×{proxySize[1]}</span>
    {/if}
    {#if size}<span class="badge r">SOURCE {size[0]}×{size[1]}</span>{/if}
    {#if sharp?.soft}
      <span class="badge r2 soft">UPSCALED {sharp.scale.toFixed(2)}×</span>
    {/if}
    {#if player.waiting}<span class="badge wait">LOADING</span>{/if}
  </div>

  <div class="transport">
    <button class="btn icon" type="button" aria-label="Previous cut" title="Previous cut (↑)" disabled={!segs.length} onclick={() => jumpCut(-1)}>
      <svg viewBox="0 0 12 12" aria-hidden="true"><rect x="1" y="1.5" width="1.6" height="9" /><path d="M11 1.5 L3.5 6 L11 10.5 Z" /></svg>
    </button>
    <button
      class="btn icon play"
      type="button"
      aria-label={player.playing ? "Pause" : "Play"}
      title={player.playing ? "Pause (Space)" : "Play (Space)"}
      disabled={!segs.length}
      onclick={() => player.toggle()}
    >
      {#if player.playing}
        <svg viewBox="0 0 12 12" aria-hidden="true"><rect x="1.5" y="1" width="3" height="10" /><rect x="7.5" y="1" width="3" height="10" /></svg>
      {:else}
        <svg viewBox="0 0 12 12" aria-hidden="true"><path d="M2 1 L11 6 L2 11 Z" /></svg>
      {/if}
    </button>
    <button class="btn icon" type="button" aria-label="Next cut" title="Next cut (↓)" disabled={!segs.length} onclick={() => jumpCut(1)}>
      <svg viewBox="0 0 12 12" aria-hidden="true"><path d="M1 1.5 L8.5 6 L1 10.5 Z" /><rect x="9.4" y="1.5" width="1.6" height="9" /></svg>
    </button>
    <span class="tc" aria-label="Playhead">{timecode(player.time, fps)}</span><span class="tc dim">/</span><span class="tc dim"
      >{timecode(end, fps)}</span
    >
    <span class="nowinfo">
      <span class="now">
        {#if current}{current.id} · {currentMedia?.name ?? current.source}{/if}
      </span>
      {#if music}<span class="nowmusic" title={music}>♪ {music}</span>{/if}
    </span>
  </div>
</section>

<style>
  .viewer {
    grid-area: view;
    min-width: 0;
    min-height: 0;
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
    flex: 1;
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
  /* As large as the panel allows while staying 16:9. */
  .stage {
    position: relative;
    flex: 1 1 0;
    min-height: 120px;
    aspect-ratio: 16 / 9;
    max-width: 100%;
    align-self: center;
    background: var(--stage);
    border-radius: 4px;
    overflow: hidden;
    display: grid;
    place-items: center;
    user-select: none;
  }
  .win {
    position: absolute;
    overflow: hidden;
  }
  /* Output view outlines the export's frame, so bars from a crop of another shape read as part of it. */
  .output .win {
    background: #000;
    outline: 1px solid rgba(255, 255, 255, 0.16);
    outline-offset: -1px;
  }
  .pic {
    position: absolute;
  }
  video,
  .pic img {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    object-fit: contain;
    pointer-events: none;
  }
  /* The standby stays decoded but invisible, so swapping it in shows a ready frame. */
  video {
    opacity: 0;
  }
  video.on {
    opacity: 1;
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
    pointer-events: none;
  }
  .badge.r,
  .badge.r2 {
    left: auto;
    right: 8px;
  }
  .badge.r2 {
    top: 30px;
  }
  .badge.soft {
    background: var(--warn);
    color: #16110a;
  }
  .badge.wait {
    top: auto;
    bottom: 8px;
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
    text-align: left;
  }
  .transport {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .icon {
    width: 34px;
    height: 30px;
    padding: 0;
    display: grid;
    place-items: center;
  }
  .icon svg {
    width: 12px;
    height: 12px;
    fill: currentColor;
  }
  .play {
    width: 40px;
  }
  .tc {
    font: 500 0.9rem var(--mono);
    font-variant-numeric: tabular-nums;
  }
  .tc:first-of-type {
    margin-left: 6px;
  }
  .tc.dim {
    color: var(--muted);
    font-weight: 400;
  }
  .nowinfo {
    margin-left: auto;
    min-width: 0;
    display: flex;
    flex-direction: column;
    align-items: flex-end;
  }
  .now,
  .nowmusic {
    font-size: 0.8rem;
    color: var(--muted);
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .nowmusic {
    font: 0.7rem var(--mono);
  }
</style>
