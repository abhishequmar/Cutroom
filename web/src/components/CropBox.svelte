<script lang="ts">
  /**
   * The orange frame drawn over the shot in the Frame view. Drag inside to move it,
   * drag a corner to resize it (it keeps the format's shape), double-click for the
   * largest frame. Arrow keys nudge it when focused (Shift for bigger steps).
   * Positions are fractions of the parent, which is the whole picture.
   */
  import { fullCrop, moveCrop, resizeCrop, type Handle, type Size } from "../lib/frame";
  import type { Crop } from "../lib/types";

  interface Props {
    crop: Crop;
    size: Size;
    out: Size;
    editable: boolean;
    /** Claude just changed this frame. */
    flash?: boolean;
    /** Called as the frame changes during a drag. */
    ondrag: (c: Crop) => void;
    /** Called when the drag ends: the frame to keep, or null to put it back. */
    ondone: (c: Crop | null) => void;
  }

  let { crop, size, out, editable, flash = false, ondrag, ondone }: Props = $props();

  const SNAP_PX = 8;
  const DRAG_PX = 3;
  const NUDGE_COMMIT_MS = 600;
  const HANDLES: Handle[] = ["nw", "ne", "sw", "se"];

  let box: HTMLDivElement;
  let drag: { handle: Handle | null; rect: DOMRect; x0: number; y0: number; c0: Crop; moved: boolean } | null = null;
  let snapped = $state(false);
  let nudge: { c: Crop; timer: ReturnType<typeof setTimeout> } | null = null;

  function down(e: PointerEvent) {
    if (!editable || e.button > 0) return;
    e.preventDefault();
    const parent = box.parentElement;
    if (!parent) return;
    const handle = ((e.target as HTMLElement).dataset.h as Handle | undefined) ?? null;
    drag = { handle, rect: parent.getBoundingClientRect(), x0: e.clientX, y0: e.clientY, c0: { ...crop }, moved: false };
    box.setPointerCapture(e.pointerId);
    box.focus({ preventScroll: true });
  }

  function move(e: PointerEvent) {
    if (!drag) return;
    const { rect, c0 } = drag;
    if (!drag.moved && Math.hypot(e.clientX - drag.x0, e.clientY - drag.y0) < DRAG_PX) return;
    drag.moved = true;
    if (drag.handle) {
      const p = { x: (e.clientX - rect.left) / rect.width, y: (e.clientY - rect.top) / rect.height };
      snapped = false;
      ondrag(resizeCrop(c0, drag.handle, p, size, out));
    } else {
      const snap: Size = e.shiftKey ? [0, 0] : [SNAP_PX / rect.width, SNAP_PX / rect.height];
      const m = moveCrop(c0, (e.clientX - drag.x0) / rect.width, (e.clientY - drag.y0) / rect.height, snap);
      snapped = m.snapped;
      ondrag({ x: m.x, y: m.y, w: m.w, h: m.h });
    }
  }

  function up(cancel: boolean) {
    if (!drag) return;
    const moved = drag.moved;
    drag = null;
    snapped = false;
    ondone(cancel || !moved ? null : crop);
  }

  function key(e: KeyboardEvent) {
    if (!editable) return;
    const step = e.shiftKey ? 0.05 : 0.01;
    const d: Record<string, [number, number]> = {
      ArrowLeft: [-step, 0],
      ArrowRight: [step, 0],
      ArrowUp: [0, -step],
      ArrowDown: [0, step],
    };
    if (e.key === "Escape" && nudge) {
      clearTimeout(nudge.timer);
      nudge = null;
      ondone(null);
    } else if (d[e.key]) {
      const base = nudge?.c ?? crop;
      const m = moveCrop(base, d[e.key][0], d[e.key][1]);
      const c = { x: m.x, y: m.y, w: m.w, h: m.h };
      clearTimeout(nudge?.timer);
      ondrag(c);
      // A run of key presses is sent as one edit once you pause.
      nudge = {
        c,
        timer: setTimeout(() => {
          nudge = null;
          ondone(c);
        }, NUDGE_COMMIT_MS),
      };
    } else {
      return;
    }
    // Keeps the viewer's arrow keys (step a frame, jump a cut) from also firing.
    e.preventDefault();
    e.stopPropagation();
  }

  function full() {
    if (!editable) return;
    const c = fullCrop(size, out);
    ondrag(c);
    ondone(c);
  }
</script>

<div
  bind:this={box}
  class="cropbox"
  class:locked={!editable}
  class:snapped
  class:flash
  style:left="{crop.x * 100}%"
  style:top="{crop.y * 100}%"
  style:width="{crop.w * 100}%"
  style:height="{crop.h * 100}%"
  role="slider"
  tabindex="0"
  aria-label="Frame. Drag to move, drag a corner to resize, arrow keys nudge, double-click for the largest frame."
  aria-valuetext="x {Math.round(crop.x * 100)}%, y {Math.round(crop.y * 100)}%, width {Math.round(crop.w * 100)}%"
  aria-valuenow={Math.round(crop.w * 100)}
  aria-disabled={!editable}
  onpointerdown={down}
  onpointermove={move}
  onpointerup={() => up(false)}
  onpointercancel={() => up(true)}
  onlostpointercapture={() => up(false)}
  onkeydown={key}
  ondblclick={full}
>
  <i class="g v1"></i><i class="g v2"></i><i class="g h1"></i><i class="g h2"></i>
  {#if snapped}<i class="mid"></i>{/if}
  {#each HANDLES as h (h)}<span class="hdl" data-h={h}></span>{/each}
</div>

<style>
  .cropbox {
    position: absolute;
    border: 1.5px solid var(--you);
    box-shadow: 0 0 0 9999px rgba(3, 4, 8, 0.62);
    cursor: move;
    touch-action: none;
    outline-offset: 3px;
  }
  .cropbox.flash {
    animation: flash 1.8s ease-out;
  }
  @keyframes flash {
    0%,
    40% {
      border-color: var(--claude);
      outline: 2px solid var(--claude);
    }
  }
  .cropbox.locked {
    cursor: not-allowed;
    opacity: 0.55;
  }
  .g {
    position: absolute;
    background: rgba(255, 255, 255, 0.22);
    pointer-events: none;
  }
  .v1,
  .v2 {
    top: 0;
    bottom: 0;
    width: 1px;
  }
  .v1 {
    left: 33.33%;
  }
  .v2 {
    left: 66.66%;
  }
  .h1,
  .h2 {
    left: 0;
    right: 0;
    height: 1px;
  }
  .h1 {
    top: 33.33%;
  }
  .h2 {
    top: 66.66%;
  }
  /* Shown while the frame's centre sits on the middle of the shot. */
  .mid {
    position: absolute;
    left: 50%;
    top: 50%;
    width: 10px;
    height: 10px;
    margin: -5px 0 0 -5px;
    border: 1.5px solid var(--you);
    border-radius: 50%;
    pointer-events: none;
  }
  .hdl {
    position: absolute;
    width: 14px;
    height: 14px;
    background: var(--you);
    border: 2px solid var(--stage);
    border-radius: 2px;
  }
  .locked .hdl {
    display: none;
  }
  .hdl[data-h="nw"] {
    left: -8px;
    top: -8px;
    cursor: nwse-resize;
  }
  .hdl[data-h="ne"] {
    right: -8px;
    top: -8px;
    cursor: nesw-resize;
  }
  .hdl[data-h="sw"] {
    left: -8px;
    bottom: -8px;
    cursor: nesw-resize;
  }
  .hdl[data-h="se"] {
    right: -8px;
    bottom: -8px;
    cursor: nwse-resize;
  }
</style>
