<script lang="ts">
  import { tick, untrack } from "svelte";
  import { api } from "../lib/api";
  import { claude } from "../lib/claude.svelte";
  import {
    dropIndex,
    dropPoint,
    moveCommand,
    reorder,
    SNAP_NAMES,
    snapPoints,
    tickStep,
    trimCommand,
    trimEdge,
    type Edge,
    type SnapPoint,
    type SourceMarks,
    type TrimLimits,
    type TrimResult,
  } from "../lib/edit";
  import { musicEnd, precise, secs } from "../lib/format";
  import { live } from "../lib/live.svelte";
  import { cachedMarks, loadMarks } from "../lib/marks";
  import { player } from "../lib/player/player.svelte";
  import { indexAt, segments } from "../lib/player/segments";
  import type { Clip } from "../lib/types";
  import { ui } from "../lib/ui.svelte";

  const COLORS = ["--m1", "--m2", "--m3", "--m4"];
  /** Shortest clip a trim can leave, seconds. */
  const MIN_LENGTH = 0.2;
  /** How close (in pixels) an edge has to come to a snap point. */
  const SNAP_PX = 8;
  /** Closest zoom: pixels per second. */
  const MAX_PPS = 320;
  /** Pointer travel before a press on a clip becomes a drag. */
  const DRAG_PX = 5;

  type MoveDrag = { kind: "move"; id: string; x0: number; dx: number; idx: number | null; pps: number };
  type TrimDrag = {
    kind: "trim";
    id: string;
    edge: Edge;
    x0: number;
    clip: Clip;
    /** Where the clip starts on the timeline; it stays put while either edge moves. */
    start: number;
    limits: TrimLimits;
    points: SnapPoint[];
    result: TrimResult;
    pps: number;
  };

  let width = $state(600);
  let zoom = $state(1);
  let scroller = $state<HTMLDivElement>();
  let inner = $state<HTMLDivElement>();
  let drag = $state<MoveDrag | TrimDrag | null>(null);
  /** An edit on its way to the server, shown until the version it was made on is replaced. */
  let pending = $state.raw<{ base: number; seq: Clip[] } | null>(null);
  let suppressClick = false;
  let scrubbing = false;

  const t = $derived(live.timeline);
  const waiting = $derived(!!pending && !!t && pending.base === t.version);
  const editable = $derived(!!t && !claude.locked && !waiting && live.connection === "live");

  /** The sequence as drawn: the live trim or the edit in flight, else the server's. */
  const seq = $derived.by<Clip[]>(() => {
    if (!t) return [];
    const d = drag;
    if (d?.kind === "trim") return t.sequence.map((c) => (c.id === d.id ? { ...c, in: d.result.in, out: d.result.out } : c));
    if (pending && pending.base === t.version) return pending.seq;
    return t.sequence;
  });
  const starts = $derived.by(() => {
    let at = 0;
    return seq.map((c) => {
      const s = at;
      at += c.out - c.in;
      return s;
    });
  });
  const total = $derived(seq.reduce((sum, c) => sum + c.out - c.in, 0));

  // Zoom: 1 fits the whole edit; the scale holds still while you drag.
  const committed = $derived(t ? t.sequence.reduce((sum, c) => sum + c.out - c.in, 0) : 0);
  const span = $derived(t ? Math.max(committed, musicEnd(t)) + 1 : 10);
  /**
   * The span "fit" shows. It grows with the edit but doesn't shrink after each trim, so
   * the scale holds still under your pointer; Fit (or the edit dropping below half) resets it.
   */
  let fitSpan = $state(0);
  $effect(() => {
    if (span > fitSpan || span < fitSpan / 2) fitSpan = span;
  });
  const fit = $derived(Math.max(1, (width - 2) / Math.max(span, fitSpan)));
  const maxZoom = $derived(Math.max(1, MAX_PPS / fit));
  const pps = $derived(drag ? drag.pps : fit * Math.min(zoom, maxZoom));
  const innerSpan = $derived(Math.max(span, fitSpan, total + 1));
  const step = $derived(tickStep(pps));
  const ticks = $derived(Array.from({ length: Math.floor(innerSpan / step) + 1 }, (_, i) => i * step));

  const tracks = $derived(t?.audio.soundtracks ?? []);
  const name = (source: string) => live.media[source]?.name ?? source;
  const countLine = $derived(
    t
      ? `${seq.length} ${seq.length === 1 ? "clip" : "clips"} · ${secs(total)} · ${tracks.length} ${
          tracks.length === 1 ? "soundtrack" : "soundtracks"
        }`
      : "",
  );

  // Housekeeping when the timeline changes under us.

  $effect(() => {
    if (pending && t && t.version !== pending.base) pending = null;
  });

  // Claude (or an undo) removed the clip you are dragging: let go of it.
  $effect(() => {
    const d = drag;
    if (d && t && !t.sequence.some((c) => c.id === d.id)) drag = null;
  });

  let lastProject = live.project;
  $effect(() => {
    const p = live.project;
    if (p === lastProject) return;
    lastProject = p;
    untrack(() => {
      ui.clip = null;
      ui.song = null;
      zoom = 1;
      fitSpan = 0;
      drag = null;
      pending = null;
    });
  });

  // Forget a timeline pick that is gone, or that you replaced by picking something in the bin.
  $effect(() => {
    if (!t) return;
    const clip = ui.clip ? t.sequence.find((c) => c.id === ui.clip) : null;
    if (ui.clip && (!clip || clip.source !== ui.selected)) ui.clip = null;
    const song = ui.song ? t.audio.soundtracks.flatMap((tr) => tr.items).find((i) => i.id === ui.song) : null;
    if (ui.song && (!song || song.source !== ui.selected)) ui.song = null;
  });

  // Tell the server what is picked, so Claude's get_selection can see it.
  let reported = "";
  $effect(() => {
    const body = JSON.stringify({ clips: ui.clip ? [ui.clip] : [], songs: ui.song ? [ui.song] : [] });
    const key = `${live.project}:${body}`;
    if (!live.project || live.connection !== "live" || key === reported) return;
    reported = key;
    api("/selection", { method: "PUT", body }).catch(() => {});
  });

  // Seeking and zoom

  function timeAt(clientX: number): number {
    if (!inner) return 0;
    return (clientX - inner.getBoundingClientRect().left) / pps;
  }

  function rulerDown(e: PointerEvent) {
    if (e.button > 0) return;
    scrubbing = true;
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    player.seek(timeAt(e.clientX));
  }

  function rulerMove(e: PointerEvent) {
    if (scrubbing) player.seek(timeAt(e.clientX));
  }

  function rulerKey(e: KeyboardEvent) {
    const by = e.shiftKey ? 5 : 1;
    if (e.key === "ArrowLeft") player.seek(player.time - by);
    else if (e.key === "ArrowRight") player.seek(player.time + by);
    else return;
    e.preventDefault();
    e.stopPropagation();
  }

  /** Zoom to `z`, keeping timeline time `anchor` under pixel `x` of the visible lane. */
  async function zoomTo(z: number, anchor = player.time, x?: number) {
    if (z <= 1) fitSpan = span;
    zoom = Math.min(Math.max(z, 1), maxZoom);
    await tick();
    if (!scroller) return;
    scroller.scrollLeft = anchor * pps - (x ?? scroller.clientWidth / 2);
  }

  // Ctrl + wheel (or a trackpad pinch) zooms around the pointer. Not passive, so it can stop the page zooming.
  $effect(() => {
    const el = scroller;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      const x = e.clientX - el.getBoundingClientRect().left;
      void zoomTo(zoom * Math.exp(-e.deltaY * 0.0025), (el.scrollLeft + x) / pps, x);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  });

  // Keep the playhead in view while playing.
  $effect(() => {
    const x = player.time * pps;
    if (!player.playing || !scroller) return;
    untrack(() => {
      const el = scroller!;
      if (drag || x < el.scrollLeft || x > el.scrollLeft + el.clientWidth - 24) el.scrollLeft = x - el.clientWidth * 0.1;
    });
  });

  // Edits

  async function send(commands: object[], preview: Clip[]) {
    if (!t) return;
    pending = { base: t.version, seq: preview };
    const result = await live.commands(commands);
    if (result === null) pending = null;
  }

  function pick(c: Clip, i: number) {
    ui.pickClip(c.id, c.source);
    player.seek(starts[i] ?? 0);
  }

  function pressClip(e: PointerEvent, c: Clip) {
    suppressClick = false;
    if (e.button > 0 || !editable || seq.length < 2) return;
    drag = { kind: "move", id: c.id, x0: e.clientX, dx: 0, idx: null, pps };
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
  }

  function dragClip(e: PointerEvent) {
    if (drag?.kind !== "move" || !t) return;
    drag.dx = e.clientX - drag.x0;
    if (drag.idx === null && Math.abs(drag.dx) < DRAG_PX) return;
    drag.idx = dropIndex(t.sequence, drag.id, timeAt(e.clientX));
  }

  function dropClip(cancel: boolean) {
    if (drag?.kind !== "move") return;
    const { id, idx } = drag;
    drag = null;
    if (idx === null || !t) return;
    suppressClick = true;
    const cmd = cancel ? null : moveCommand(t.sequence, id, idx);
    if (cmd) void send([cmd], reorder(t.sequence, id, idx));
  }

  function clickClip(c: Clip, i: number) {
    if (suppressClick) {
      suppressClick = false;
      return;
    }
    pick(c, i);
  }

  function pressEdge(e: PointerEvent, c: Clip, i: number, edge: Edge) {
    if (e.button > 0 || !editable || !t || !live.project) return;
    e.preventDefault();
    e.stopPropagation();
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    const project = live.project;
    const duration = live.media[c.source]?.info?.duration ?? null;
    const start = starts[i];
    const music = t.audio.soundtracks.flatMap((tr) => tr.items.flatMap((it) => [it.start, it.start + it.out - it.in]));
    const playhead = player.time;
    const pointsFor = (marks: SourceMarks | null) => snapPoints(c, start, duration, marks, playhead, music);
    const marks = cachedMarks(project, c.source);
    drag = {
      kind: "trim",
      id: c.id,
      edge,
      x0: e.clientX,
      clip: { ...c },
      start,
      limits: { duration, minLength: MIN_LENGTH, fps: t.format.fps, tolerance: SNAP_PX / pps },
      points: pointsFor(marks),
      result: { in: c.in, out: c.out, snap: null, limited: false },
      pps,
    };
    ui.pickClip(c.id, c.source);
    if (!marks) {
      void loadMarks(project, c.source).then((m) => {
        if (m && drag?.kind === "trim" && drag.id === c.id) drag.points = pointsFor(m);
      });
    }
  }

  function dragEdge(e: PointerEvent) {
    if (drag?.kind !== "trim") return;
    const d = drag;
    // Shift trims freely, without snapping.
    const limits = e.shiftKey ? { ...d.limits, tolerance: 0 } : d.limits;
    d.result = trimEdge(d.clip, d.edge, (e.clientX - d.x0) / d.pps, limits, d.points);
  }

  function dropEdge(cancel: boolean) {
    if (drag?.kind !== "trim") return;
    const d = $state.snapshot(drag) as TrimDrag;
    drag = null;
    if (cancel || !t) return;
    const cmd = trimCommand(d.clip, d.result);
    if (cmd) void send([cmd], t.sequence.map((c) => (c.id === d.id ? { ...c, in: d.result.in, out: d.result.out } : c)));
  }

  function clipKey(e: KeyboardEvent, c: Clip) {
    if (!t) return;
    const from = t.sequence.findIndex((x) => x.id === c.id);
    if (e.altKey && (e.key === "ArrowLeft" || e.key === "ArrowRight")) {
      e.preventDefault();
      e.stopPropagation();
      const cmd = editable ? moveCommand(t.sequence, c.id, from + (e.key === "ArrowLeft" ? -1 : 1)) : null;
      if (cmd) void send([cmd], reorder(t.sequence, c.id, from + (e.key === "ArrowLeft" ? -1 : 1)));
    } else if ((e.key === "Delete" || e.key === "Backspace") && !e.altKey && !e.ctrlKey && !e.metaKey) {
      e.preventDefault();
      if (editable) void send([{ type: "remove_clip", clip: c.id }], t.sequence.filter((x) => x.id !== c.id));
    }
  }

  /** Q and W trim the start or end of the clip under the playhead to the playhead. Escape clears the pick. */
  function onKey(e: KeyboardEvent) {
    if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || !t) return;
    const el = e.target as HTMLElement | null;
    if (el?.closest("input, select, textarea, dialog, [contenteditable]")) return;
    if (e.key === "Escape") {
      ui.clip = null;
      ui.song = null;
      return;
    }
    const key = e.key.toLowerCase();
    if ((key !== "q" && key !== "w") || !editable) return;
    e.preventDefault();
    if (player.playing) player.pause();
    const segs = segments(t);
    const i = indexAt(segs, player.time);
    if (i < 0) return;
    const c = t.sequence[i];
    const s = segs[i];
    const limits = {
      duration: live.media[c.source]?.info?.duration ?? null,
      minLength: MIN_LENGTH,
      fps: t.format.fps,
      tolerance: 0,
    };
    const edge: Edge = key === "q" ? "in" : "out";
    const r = trimEdge(c, edge, player.time - (edge === "in" ? s.start : s.end), limits);
    const cmd = trimCommand(c, r);
    if (!cmd) return;
    void send([cmd], t.sequence.map((x) => (x.id === c.id ? { ...x, in: r.in, out: r.out } : x)));
    // The clip still starts where it did, so the playhead lands on its new first frame.
    if (edge === "in") player.seek(s.start);
  }

  // What to draw for the drag in progress.
  const moving = $derived(drag?.kind === "move" && drag.idx !== null ? drag : null);
  const marker = $derived(moving && t ? dropPoint(t.sequence, moving.id, moving.idx!) : null);
  const trimming = $derived(drag?.kind === "trim" ? drag : null);
  const trimAt = $derived(
    trimming ? (trimming.edge === "in" ? trimming.start : trimming.start + trimming.result.out - trimming.result.in) : 0,
  );
</script>

<svelte:window onkeydown={onKey} />

<section class="tl" class:locked={claude.locked} aria-label="Timeline">
  <div class="tlbar">
    <div class="phead inline">Timeline&nbsp;<span class="count">{countLine}</span></div>
    {#if claude.locked}
      <div class="lockmsg" role="status">Claude is editing. The timeline unlocks when it finishes.</div>
    {/if}
    {#if t}
      <div class="zoom" role="group" aria-label="Zoom">
        <button class="btn sm" type="button" aria-label="Zoom out" disabled={zoom <= 1} onclick={() => zoomTo(zoom / 1.6)}>−</button>
        <button class="btn sm" type="button" disabled={zoom <= 1 && fitSpan <= span} onclick={() => zoomTo(1)}>Fit</button>
        <button class="btn sm" type="button" aria-label="Zoom in" disabled={zoom >= maxZoom} onclick={() => zoomTo(zoom * 1.6)}
          >+</button
        >
      </div>
    {/if}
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

      <div class="tlscroll" bind:clientWidth={width} bind:this={scroller}>
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <div
          class="tlinner"
          style="width: {innerSpan * pps}px"
          bind:this={inner}
          onclick={(e) => {
            if (!(e.target as HTMLElement).closest(".card, .mitem, .ruler")) player.seek(timeAt(e.clientX));
          }}
        >
          <div
            class="ruler"
            role="slider"
            tabindex="0"
            aria-label="Playhead"
            aria-valuemin={0}
            aria-valuemax={Math.round(total * 100) / 100}
            aria-valuenow={Math.round(player.time * 100) / 100}
            aria-valuetext={secs(player.time)}
            onpointerdown={rulerDown}
            onpointermove={rulerMove}
            onpointerup={() => (scrubbing = false)}
            onpointercancel={() => (scrubbing = false)}
            onkeydown={rulerKey}
          >
            {#each ticks as s (s)}
              <span class="tick" class:minor={s % 1 !== 0} style="left: {s * pps}px">{s % 1 === 0 ? secs(s) : ""}</span>
            {/each}
          </div>

          <div class="lane">
            {#if seq.length === 0}
              <span class="mempty">No clips yet. Ask Claude for a first cut, or add a clip from the bin.</span>
            {/if}
            {#each seq as c, i (c.id)}
              {@const m = live.media[c.source]}
              {@const framed = c.crop.w < 0.999 || c.crop.h < 0.999}
              {@const len = c.out - c.in}
              <div
                class="card"
                class:sel={ui.clip === c.id}
                class:flash={claude.flash.has(c.id)}
                class:dragging={moving?.id === c.id}
                class:trimming={trimming?.id === c.id}
                style="width: {len * pps}px{moving?.id === c.id ? `; transform: translateX(${moving.dx}px)` : ''}"
              >
                <button
                  type="button"
                  class="cbody"
                  title="{c.id} · {name(c.source)} · {precise(len)}"
                  aria-label="{name(c.source)}, {c.id}, {precise(len)}. Alt and arrow keys move it, Delete removes it."
                  onpointerdown={(e) => pressClip(e, c)}
                  onpointermove={dragClip}
                  onpointerup={() => dropClip(false)}
                  onpointercancel={() => dropClip(true)}
                  onlostpointercapture={() => dropClip(false)}
                  onclick={() => clickClip(c, i)}
                  onkeydown={(e) => clipKey(e, c)}
                >
                  <span class="cin" style={m?.files.thumb ? `background-image: url("${m.files.thumb}")` : ""}>
                    <span class="tags">
                      {#if framed}<span class="tag">Framed</span>{/if}
                      {#if c.setBy === "you"}<span class="tag you">You</span>{/if}
                      {#if c.setBy === "claude"}<span class="tag claude">Claude</span>{/if}
                    </span>
                    <span class="cl">{name(c.source)}</span>
                    <span class="cd">{c.id} · {precise(len)}</span>
                  </span>
                </button>
                {#if editable || trimming?.id === c.id}
                  <!-- svelte-ignore a11y_no_static_element_interactions -->
                  <span
                    class="trim in"
                    title="Drag to trim the start. Shift turns off snapping."
                    onpointerdown={(e) => pressEdge(e, c, i, "in")}
                    onpointermove={dragEdge}
                    onpointerup={() => dropEdge(false)}
                    onpointercancel={() => dropEdge(true)}
                  ></span>
                  <!-- svelte-ignore a11y_no_static_element_interactions -->
                  <span
                    class="trim out"
                    title="Drag to trim the end. Shift turns off snapping."
                    onpointerdown={(e) => pressEdge(e, c, i, "out")}
                    onpointermove={dragEdge}
                    onpointerup={() => dropEdge(false)}
                    onpointercancel={() => dropEdge(true)}
                  ></span>
                {/if}
              </div>
            {/each}
          </div>

          <div class="alane" class:muted={t.audio.clipAudio.mute}>
            {#each seq as c (c.id)}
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
                  class:sel={ui.song === it.id}
                  class:flash={claude.flash.has(it.id)}
                  style="left: {it.start * pps}px; width: {(it.out - it.in) * pps}px"
                  title="{it.id} · {name(it.source)} · {secs(it.start)}–{secs(end)}"
                  onclick={() => ui.pickSong(it.id, it.source)}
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

          {#if marker !== null}
            <div class="dropmark" style="left: {marker * pps}px"></div>
          {/if}
          {#if trimming}
            {@const r = trimming.result}
            <div class="snapline" class:snapped={!!r.snap} class:limited={r.limited} style="left: {trimAt * pps}px">
              <span class="readout" class:right={trimAt * pps < 140}>
                {trimming.edge === "in" ? "Start" : "End"}
                {precise(trimming.edge === "in" ? r.in : r.out)} · {precise(r.out - r.in)} long{#if r.snap}
                  · {SNAP_NAMES[r.snap.kind]}{:else if r.limited}
                  · {r.out - r.in <= MIN_LENGTH + 0.001 ? "Shortest clip" : "End of the shot"}{/if}
              </span>
            </div>
          {/if}
          <div class="endline" style="left: {total * pps}px"><span>END</span></div>
          <div class="playhead" style="transform: translateX({player.time * pps}px)"></div>
        </div>
      </div>
    </div>
    <p class="hint">
      Drag a clip to reorder it, or drag its edges to trim; edges snap to the playhead, scene changes, speech and
      songs (hold Shift for a free trim). Q and W trim the clip under the playhead to it; Alt + ← → moves a picked clip,
      Delete removes it. Ctrl + scroll zooms. Space plays, ← → step a frame, ↑ ↓ jump between cuts.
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
    min-height: 26px;
  }
  .phead.inline {
    padding: 0;
    justify-content: flex-start;
  }
  .lockmsg {
    font-size: 0.78rem;
    color: var(--claude);
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .lockmsg::before {
    content: "";
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--claude);
    animation: pulse 1s infinite alternate;
  }
  @keyframes pulse {
    to {
      opacity: 0.3;
    }
  }
  .zoom {
    margin-left: auto;
    display: flex;
    gap: 4px;
  }
  .zoom .btn {
    min-width: 28px;
  }
  .hint {
    font-size: 0.74rem;
    color: var(--muted);
    margin-top: 8px;
    max-width: 110ch;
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
    overflow-x: auto;
    overflow-y: hidden;
    min-width: 0;
  }
  .tlinner {
    position: relative;
    min-width: 100%;
    cursor: text;
  }
  .ruler {
    cursor: pointer;
    position: relative;
    height: 22px;
    border-bottom: 1px solid var(--line);
    touch-action: none;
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
    pointer-events: none;
  }
  .tick.minor {
    top: 14px;
    height: 8px;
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
    position: relative;
    height: 100%;
    padding: 0 1px;
  }
  .cbody {
    display: block;
    width: 100%;
    height: 100%;
    padding: 0;
    border: 0;
    background: none;
    cursor: grab;
    text-align: left;
    touch-action: none;
  }
  .tl.locked .cbody,
  .tl.locked .mitem {
    cursor: not-allowed;
  }
  .card.dragging {
    z-index: 5;
    opacity: 0.9;
  }
  .card.dragging .cbody {
    cursor: grabbing;
  }
  .card.dragging .cin {
    box-shadow: 0 10px 24px rgba(0, 0, 0, 0.5);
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
  .cbody:focus-visible .cin {
    outline: 2px solid var(--you);
    outline-offset: -2px;
  }
  .card.flash .cin,
  .mitem.flash {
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

  /* Trim handles: the outer edges of a clip, shown on hover. */
  .trim {
    position: absolute;
    top: 0;
    bottom: 0;
    width: 8px;
    z-index: 2;
    cursor: ew-resize;
    touch-action: none;
  }
  /* Inside the clip, so at a cut the end of one and the start of the next never overlap. */
  .trim.in {
    left: 1px;
  }
  .trim.out {
    right: 1px;
  }
  .trim::after {
    content: "";
    position: absolute;
    top: 2px;
    bottom: 2px;
    width: 4px;
    border-radius: 2px;
    background: var(--you);
    opacity: 0;
    transition: opacity 0.12s;
  }
  .trim.in::after {
    left: 1px;
  }
  .trim.out::after {
    right: 1px;
  }
  .card:hover .trim::after {
    opacity: 0.55;
  }
  .card .trim:hover::after,
  .card.trimming .trim::after {
    opacity: 1;
  }
  .card.trimming .cin {
    outline: 2px solid var(--you);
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
  .dropmark {
    position: absolute;
    top: 22px;
    height: 78px;
    width: 3px;
    margin-left: -1.5px;
    border-radius: 2px;
    background: var(--you);
    pointer-events: none;
    z-index: 6;
  }
  .snapline {
    position: absolute;
    top: 0;
    bottom: 0;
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
  .readout {
    position: absolute;
    top: 3px;
    right: 4px;
    font: 0.62rem var(--mono);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    padding: 2px 5px;
    border-radius: 3px;
    background: var(--panel-2);
    border: 1px solid var(--line);
    color: var(--fg);
  }
  .readout.right {
    right: auto;
    left: 4px;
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
