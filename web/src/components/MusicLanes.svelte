<script lang="ts">
  import { claude } from "../lib/claude.svelte";
  import { desk } from "../lib/desk.svelte";
  import { secs, precise } from "../lib/format";
  import { live } from "../lib/live.svelte";
  import { marks } from "../lib/marks.svelte";
  import { clipAudible, itemEnd, rangesWithin, speechOnTimeline } from "../lib/mix";
  import {
    barsOnTimeline,
    moveSong,
    musicSnapPoints,
    MUSIC_SNAP_NAMES,
    overlapping,
    trimCommands,
    trimSong,
    withSong,
    type MoveResult,
    type MusicSnap,
    type SongEdge,
    type SongTrim,
  } from "../lib/music";
  import { player } from "../lib/player/player.svelte";
  import type { Clip, MusicItem, Soundtrack } from "../lib/types";
  import { ui } from "../lib/ui.svelte";
  import Wave from "./Wave.svelte";

  let {
    pps,
    seq,
    videoEnd,
    editable,
    colors,
  }: {
    pps: number;
    /** The video track as drawn (a trim in progress included), for duck stripes. */
    seq: Clip[];
    videoEnd: number;
    editable: boolean;
    colors: string[];
  } = $props();

  const LANE = 52;
  const SNAP_PX = 8;
  const DRAG_PX = 5;
  /** Nudge with Alt + ← →, seconds (Shift: one frame). */
  const NUDGE = 0.5;

  type MoveDrag = {
    kind: "move";
    id: string;
    from: string;
    target: string;
    x0: number;
    y0: number;
    dx: number;
    moved: boolean;
    item: MusicItem;
    points: MusicSnap[];
    result: MoveResult;
    pps: number;
  };
  type TrimDrag = {
    kind: "trim";
    id: string;
    edge: SongEdge;
    x0: number;
    item: MusicItem;
    neighbours: MusicItem[];
    points: MusicSnap[];
    duration: number | null;
    result: SongTrim;
    pps: number;
  };

  let drag = $state<MoveDrag | TrimDrag | null>(null);
  let lanes: HTMLDivElement[] = $state([]);
  let suppressClick = false;

  const t = $derived(live.timeline);
  const tracks = $derived(desk.audio?.soundtracks ?? []);
  const fps = $derived(t?.format.fps ?? 25);
  const name = (source: string) => live.media[source]?.name ?? source;
  const speaking = $derived(!!desk.audio && clipAudible(desk.audio.clipAudio));
  const speech = $derived(
    t ? speechOnTimeline({ ...t, sequence: seq }, (src) => marks.get(live.project, src)?.speechRanges ?? null) : [],
  );

  // Fetch analysis marks for what is on the timeline: speech for ducking, bars for beat markers.
  $effect(() => {
    const p = live.project;
    if (!t || !p) return;
    const sources = new Set([...t.sequence.map((c) => c.source), ...t.audio.soundtracks.flatMap((tr) => tr.items.map((i) => i.source))]);
    for (const src of sources) {
      if (live.media[src]?.analysis.status === "ready" && !marks.get(p, src)) void marks.load(p, src);
    }
  });

  // Claude (or an undo) removed the song you are dragging: let go of it.
  $effect(() => {
    const d = drag;
    if (d && !tracks.some((tr) => tr.items.some((i) => i.id === d.id))) drag = null;
  });

  function trackOf(id: string): Soundtrack | undefined {
    return tracks.find((tr) => tr.items.some((i) => i.id === id));
  }

  function songLength(source: string): number | null {
    return live.media[source]?.info?.duration ?? null;
  }

  function preview(id: string, change: Partial<MusicItem>, toTrack?: string) {
    const a = desk.audio!;
    return { ...a, soundtracks: withSong(a.soundtracks, id, change, toTrack) };
  }

  // Moving

  function press(e: PointerEvent, tr: Soundtrack, it: MusicItem) {
    suppressClick = false;
    if (e.button > 0 || !editable || !t) return;
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    drag = {
      kind: "move",
      id: it.id,
      from: tr.id,
      target: tr.id,
      x0: e.clientX,
      y0: e.clientY,
      dx: 0,
      moved: false,
      item: { ...it },
      points: musicSnapPoints({ ...t, audio: desk.audio! }, it.id, player.time),
      result: { start: it.start, snap: null, blocked: null },
      pps,
    };
  }

  function move(e: PointerEvent) {
    if (drag?.kind !== "move") return;
    const d = drag;
    const dx = e.clientX - d.x0;
    const dy = e.clientY - d.y0;
    if (!d.moved && Math.abs(dx) + Math.abs(dy) < DRAG_PX) return;
    d.moved = true;
    for (const [n, el] of lanes.entries()) {
      const r = el?.getBoundingClientRect();
      if (r && e.clientY >= r.top && e.clientY < r.bottom && tracks[n]) d.target = tracks[n].id;
    }
    const target = tracks.find((tr) => tr.id === d.target);
    if (!target) return;
    d.result = moveSong(d.item, target, dx / d.pps, d.points, e.shiftKey ? 0 : SNAP_PX / d.pps, fps);
    d.dx = (d.result.start - d.item.start) * d.pps;
  }

  function drop(cancel: boolean) {
    if (drag?.kind !== "move") return;
    const d = $state.snapshot(drag) as MoveDrag;
    drag = null;
    if (!d.moved) return;
    suppressClick = true;
    if (cancel || d.result.blocked) return;
    const sameTrack = d.target === d.from;
    if (sameTrack && Math.abs(d.result.start - d.item.start) < 1e-4) return;
    const cmd: Record<string, unknown> = { type: "move_music", item: d.id, start: d.result.start };
    if (!sameTrack) cmd.track = d.target;
    void desk.send([cmd], preview(d.id, { start: d.result.start, setBy: "you" }, d.target));
    ui.track = d.target;
  }

  function click(tr: Soundtrack, it: MusicItem) {
    if (suppressClick) {
      suppressClick = false;
      return;
    }
    ui.pickSong(it.id, it.source, tr.id);
  }

  // Trimming

  function pressEdge(e: PointerEvent, tr: Soundtrack, it: MusicItem, edge: SongEdge) {
    if (e.button > 0 || !editable || !t) return;
    e.preventDefault();
    e.stopPropagation();
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    drag = {
      kind: "trim",
      id: it.id,
      edge,
      x0: e.clientX,
      item: { ...it },
      neighbours: tr.items.filter((i) => i.id !== it.id),
      points: musicSnapPoints({ ...t, audio: desk.audio! }, it.id, player.time),
      duration: songLength(it.source),
      result: { start: it.start, in: it.in, out: it.out, snap: null, limited: false },
      pps,
    };
    ui.pickSong(it.id, it.source, tr.id);
  }

  function moveEdge(e: PointerEvent) {
    if (drag?.kind !== "trim") return;
    const d = drag;
    d.result = trimSong(d.item, d.edge, (e.clientX - d.x0) / d.pps, {
      duration: d.duration,
      neighbours: d.neighbours,
      points: d.points,
      bars: marks.get(live.project, d.item.source)?.bars ?? [],
      tolerance: e.shiftKey ? 0 : SNAP_PX / d.pps,
      fps,
    });
  }

  function dropEdge(cancel: boolean) {
    if (drag?.kind !== "trim") return;
    const d = $state.snapshot(drag) as TrimDrag;
    drag = null;
    if (cancel) return;
    const cmds = trimCommands(d.item, d.result);
    if (!cmds.length) return;
    // A start trim is two commands (trim and move); name it as the one edit it is.
    const label =
      cmds.length > 1
        ? `Trimmed the start of ${name(d.item.source)} (${d.id}): it now starts at ${precise(d.result.start)}, ${precise(d.result.in)} into the song`
        : undefined;
    void desk.send(cmds, preview(d.id, { start: d.result.start, in: d.result.in, out: d.result.out, setBy: "you" }), label);
  }

  // Keys: Alt + ← → nudges in time, Alt + ↑ ↓ moves to the soundtrack above or below, Delete removes.

  function key(e: KeyboardEvent, tr: Soundtrack, it: MusicItem) {
    if ((e.key === "Delete" || e.key === "Backspace") && !e.altKey && !e.ctrlKey && !e.metaKey) {
      e.preventDefault();
      if (!editable) return;
      const a = desk.audio!;
      const left = a.soundtracks.map((x) => (x.id === tr.id ? { ...x, items: x.items.filter((i) => i.id !== it.id) } : x));
      void desk.send([{ type: "remove_music", item: it.id }], { ...a, soundtracks: left });
      if (ui.song === it.id) ui.song = null;
      return;
    }
    if (!e.altKey) return;
    const n = tracks.findIndex((x) => x.id === tr.id);
    let start = it.start;
    let target = tr;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      const step = e.shiftKey ? 1 / fps : NUDGE;
      start = Math.max(0, Math.round((it.start + (e.key === "ArrowLeft" ? -step : step)) * 1000) / 1000);
    } else if (e.key === "ArrowUp" || e.key === "ArrowDown") {
      const next = tracks[n + (e.key === "ArrowUp" ? -1 : 1)];
      if (!next) return;
      target = next;
    } else {
      return;
    }
    e.preventDefault();
    e.stopPropagation();
    if (!editable) return;
    const blocked = overlapping(target.items, start, start + it.out - it.in, it.id);
    if (blocked) {
      live.notice = `${name(it.source)} would overlap ${name(blocked.source)} on ${target.id.toUpperCase()}.`;
      return;
    }
    const cmd: Record<string, unknown> = { type: "move_music", item: it.id, start };
    if (target.id !== tr.id) cmd.track = target.id;
    void desk.send([cmd], preview(it.id, { start, setBy: "you" }, target.id));
    ui.track = target.id;
  }

  /** What to draw for a song: the trim in progress, else as it is. */
  function shown(it: MusicItem): MusicItem {
    const d = drag;
    if (d?.kind === "trim" && d.id === it.id) return { ...it, start: d.result.start, in: d.result.in, out: d.result.out };
    return it;
  }

  const moving = $derived(drag?.kind === "move" && drag.moved ? drag : null);
  const trimming = $derived(drag?.kind === "trim" ? drag : null);
  const fromIdx = $derived(moving ? tracks.findIndex((tr) => tr.id === moving.from) : -1);
  const toIdx = $derived(moving ? tracks.findIndex((tr) => tr.id === moving.target) : -1);
</script>

<div class="mlanes" class:locked={claude.locked}>
  {#each tracks as tr, n (tr.id)}
    <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
    <div
      class="mlane"
      class:muted={tr.mute}
      class:tsel={ui.track === tr.id}
      class:drop={moving && moving.target === tr.id && moving.target !== moving.from}
      style="--tc: var({colors[n % colors.length]})"
      bind:this={lanes[n]}
      onclick={(e) => {
        if (!(e.target as HTMLElement).closest(".mitem")) ui.track = tr.id;
      }}
    >
      {#if tr.items.length === 0}<span class="mempty">Empty soundtrack. Pick a song in the Music tab to place it here.</span>{/if}
      {#each tr.items as raw (raw.id)}
        {@const it = shown(raw)}
        {@const len = it.out - it.in}
        {@const end = itemEnd(it)}
        {@const w = len * pps}
        {@const isMoving = moving?.id === it.id}
        {@const songBars = marks.get(live.project, it.source)?.bars ?? []}
        {@const barStep = Math.max(1, Math.ceil(6 / Math.max(0.01, ((songBars[1] ?? 0) - (songBars[0] ?? 0)) * pps)))}
        <div
          class="mitem"
          class:sel={ui.song === it.id}
          class:flash={claude.flash.has(it.id)}
          class:dragging={isMoving}
          class:blocked={isMoving && !!moving?.result.blocked}
          class:trimming={trimming?.id === it.id}
          style="left: {it.start * pps}px; width: {w}px{isMoving
            ? `; transform: translate(${moving!.dx}px, ${(toIdx - fromIdx) * LANE}px)`
            : ''}"
        >
          <button
            type="button"
            class="mbody"
            title="{it.id} · {name(it.source)} · {precise(it.start)}–{precise(end)}"
            aria-label="{name(it.source)} on {tr.id.toUpperCase()}, {it.id}, starts at {secs(it.start)}. Alt and arrow keys move it, Delete removes it."
            onpointerdown={(e) => press(e, tr, raw)}
            onpointermove={move}
            onpointerup={() => drop(false)}
            onpointercancel={() => drop(true)}
            onlostpointercapture={() => drop(false)}
            onclick={() => click(tr, raw)}
            onkeydown={(e) => key(e, tr, raw)}
          >
            {#each barsOnTimeline(it, songBars) as b, k (k)}
              {#if k % barStep === 0}<span class="bar" style="left: {(b - it.start) * pps}px"></span>{/if}
            {/each}
            <span class="wave"><Wave url={live.media[it.source]?.files.peaks} count={Math.min(400, w / 3)} from={it.in} to={it.out} scale={tr.mute ? 0.15 : tr.volume} /></span>
            {#if it.fadeIn > 0}<span class="fade in" style="width: {it.fadeIn * pps}px"></span>{/if}
            {#if it.fadeOut > 0}<span class="fade out" style="width: {it.fadeOut * pps}px"></span>{/if}
            {#if tr.duck.on && speaking}
              {#each rangesWithin(speech, it) as [a, b], k (k)}
                <span class="duck" style="left: {a * pps}px; width: {(b - a) * pps}px">
                  {#if (b - a) * pps > 44}<em>{tr.duck.amountDb} dB</em>{/if}
                </span>
              {/each}
            {/if}
            {#if end > videoEnd + 0.01}
              <span class="past" style="left: {(Math.max(videoEnd, it.start) - it.start) * pps}px"></span>
            {/if}
            <span class="mname">{name(it.source)}</span>
            <span class="mmeta">
              {it.id} · {secs(len)}{#if marks.get(live.project, it.source)?.tempo} · {Math.round(marks.get(live.project, it.source)!.tempo!)} BPM{/if}
              {#if it.setBy === "you"}<b class="you">· You</b>{:else if it.setBy === "claude"}<b class="claude">· Claude</b>{/if}
            </span>
          </button>
          {#if editable || trimming?.id === it.id}
            <!-- svelte-ignore a11y_no_static_element_interactions -->
            <span
              class="mtrim in"
              title="Drag to trim the start of the song. It snaps to cuts, bars and the playhead; Shift trims freely."
              onpointerdown={(e) => pressEdge(e, tr, raw, "in")}
              onpointermove={moveEdge}
              onpointerup={() => dropEdge(false)}
              onpointercancel={() => dropEdge(true)}
            ></span>
            <!-- svelte-ignore a11y_no_static_element_interactions -->
            <span
              class="mtrim out"
              title="Drag to trim the end of the song. It snaps to cuts, bars and the playhead; Shift trims freely."
              onpointerdown={(e) => pressEdge(e, tr, raw, "out")}
              onpointermove={moveEdge}
              onpointerup={() => dropEdge(false)}
              onpointercancel={() => dropEdge(true)}
            ></span>
          {/if}
        </div>
      {/each}
    </div>
  {/each}

  {#if moving}
    {@const r = moving.result}
    <div class="readout" class:warn={!!r.blocked} style="left: {r.start * pps}px; top: {toIdx * LANE + 2}px">
      {#if r.blocked}
        Overlaps {name(r.blocked.source)}
      {:else}
        Starts {precise(r.start)}{#if r.snap} · {MUSIC_SNAP_NAMES[r.snap.kind]}{/if}{#if moving.target !== moving.from} · {moving.target.toUpperCase()}{/if}
      {/if}
    </div>
  {:else if trimming}
    {@const r = trimming.result}
    {@const at = trimming.edge === "in" ? r.start : r.start + r.out - r.in}
    {@const n = tracks.findIndex((tr) => tr.id === trackOf(trimming.id)?.id)}
    <div class="snapline" class:snapped={!!r.snap} class:limited={r.limited} style="left: {at * pps}px; top: {n * LANE}px">
      <span class="tread" class:right={at * pps < 160}>
        {trimming.edge === "in" ? "Start" : "End"}
        {precise(trimming.edge === "in" ? r.in : r.out)} of the song · {precise(r.out - r.in)} long{#if r.snap}
          · {MUSIC_SNAP_NAMES[r.snap.kind]}{:else if r.limited} · {r.out - r.in <= 0.501 ? "Shortest song" : "Next to another song or the end of the file"}{/if}
      </span>
    </div>
  {/if}
</div>

<style>
  .mlanes {
    position: relative;
  }
  .mlane {
    position: relative;
    height: 52px;
    border-bottom: 1px solid var(--line);
  }
  .mlane:last-of-type {
    border-bottom: 0;
  }
  .mlane.tsel {
    background: color-mix(in srgb, var(--tc) 6%, transparent);
  }
  .mlane.drop {
    background: color-mix(in srgb, var(--tc) 18%, transparent);
  }
  .muted .mitem {
    opacity: 0.45;
  }
  .mitem {
    position: absolute;
    top: 5px;
    bottom: 5px;
  }
  .mitem.dragging {
    z-index: 8;
    opacity: 0.92;
  }
  .mbody {
    position: absolute;
    inset: 0;
    width: 100%;
    padding: 0;
    border-radius: 4px;
    overflow: hidden;
    cursor: grab;
    text-align: left;
    touch-action: none;
    color: var(--tc);
    background: color-mix(in srgb, var(--tc) 18%, var(--panel));
    border: 1px solid color-mix(in srgb, var(--tc) 55%, transparent);
  }
  .mitem.dragging .mbody {
    cursor: grabbing;
    box-shadow: 0 8px 20px rgba(0, 0, 0, 0.45);
  }
  .mitem.blocked .mbody {
    border-color: var(--warn);
    background: color-mix(in srgb, var(--warn) 18%, var(--panel));
  }
  .locked .mbody {
    cursor: not-allowed;
  }
  .mitem.sel .mbody {
    outline: 2px solid var(--playhead);
    outline-offset: -2px;
  }
  .mbody:focus-visible {
    outline: 2px solid var(--you);
    outline-offset: -2px;
  }
  .mitem.trimming .mbody {
    outline: 2px solid var(--you);
    outline-offset: -2px;
  }
  .mitem.flash .mbody {
    animation: flash 1.8s ease-out;
  }
  @keyframes flash {
    0%,
    40% {
      box-shadow:
        0 0 0 3px var(--claude) inset,
        0 0 0 2px var(--claude);
    }
    100% {
      box-shadow: 0 0 0 0 transparent;
    }
  }
  .wave {
    position: absolute;
    left: 0;
    right: 0;
    top: 30%;
    bottom: 2px;
    opacity: 0.7;
    pointer-events: none;
  }
  .bar {
    position: absolute;
    top: 0;
    bottom: 0;
    width: 1px;
    background: color-mix(in srgb, var(--tc) 40%, transparent);
    pointer-events: none;
  }
  .fade {
    position: absolute;
    top: 0;
    bottom: 0;
    pointer-events: none;
  }
  .fade.in {
    left: 0;
    background: linear-gradient(to top right, color-mix(in srgb, var(--panel) 70%, transparent) 50%, transparent 50%);
  }
  .fade.out {
    right: 0;
    background: linear-gradient(to top left, color-mix(in srgb, var(--panel) 70%, transparent) 50%, transparent 50%);
  }
  .duck {
    position: absolute;
    top: 0;
    bottom: 0;
    pointer-events: none;
    border-inline: 1px dashed var(--tc);
    background: repeating-linear-gradient(
      135deg,
      color-mix(in srgb, var(--stage) 30%, transparent) 0 4px,
      transparent 4px 8px
    );
  }
  .duck em {
    position: absolute;
    right: 3px;
    bottom: 1px;
    font: normal 0.56rem var(--mono);
    color: var(--fg);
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
  .mmeta b {
    font-weight: 600;
  }
  .mmeta .you {
    color: var(--you);
  }
  .mmeta .claude {
    color: var(--claude);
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

  /* Trim handles inside each end of a song, shown on hover. */
  .mtrim {
    position: absolute;
    top: 0;
    bottom: 0;
    width: 8px;
    z-index: 2;
    cursor: ew-resize;
    touch-action: none;
  }
  .mtrim.in {
    left: 0;
  }
  .mtrim.out {
    right: 0;
  }
  .mtrim::after {
    content: "";
    position: absolute;
    top: 3px;
    bottom: 3px;
    width: 4px;
    border-radius: 2px;
    background: var(--you);
    opacity: 0;
    transition: opacity 0.12s;
  }
  .mtrim.in::after {
    left: 1px;
  }
  .mtrim.out::after {
    right: 1px;
  }
  .mitem:hover .mtrim::after {
    opacity: 0.55;
  }
  .mitem .mtrim:hover::after,
  .mitem.trimming .mtrim::after {
    opacity: 1;
  }

  .readout,
  .tread {
    position: absolute;
    font: 0.62rem var(--mono);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    padding: 2px 5px;
    border-radius: 3px;
    background: var(--panel-2);
    border: 1px solid var(--line);
    color: var(--fg);
    pointer-events: none;
    z-index: 9;
  }
  .readout {
    transform: translateY(-100%);
    margin-top: -2px;
  }
  .readout.warn {
    color: var(--warn);
    border-color: var(--warn);
  }
  .snapline {
    position: absolute;
    height: 52px;
    border-left: 1px dashed var(--you);
    pointer-events: none;
    z-index: 6;
  }
  .snapline.snapped {
    border-left: 2px solid var(--claude);
    margin-left: -1px;
  }
  .snapline.limited {
    border-left-color: var(--warn);
  }
  .tread {
    top: -20px;
    right: 4px;
  }
  .tread.right {
    right: auto;
    left: 4px;
  }
</style>
