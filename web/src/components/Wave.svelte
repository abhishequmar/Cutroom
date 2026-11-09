<script lang="ts">
  import { bars } from "../lib/peaks";

  let {
    url,
    count = 48,
    from = 0,
    to,
    scale = 1,
  }: {
    url: string | undefined;
    count?: number;
    /** Seconds of the file to draw; the whole file by default. */
    from?: number;
    to?: number;
    /** Height of the bars (a track's volume), 0–1. */
    scale?: number;
  } = $props();

  let values = $state<number[]>([]);
  const n = $derived(Math.max(1, Math.round(count)));

  $effect(() => {
    const u = url;
    if (!u) {
      values = [];
      return;
    }
    let live = true;
    bars(u, n, from, to).then((v) => {
      if (live) values = v;
    });
    return () => {
      live = false;
    };
  });
</script>

<svg class="wv" viewBox="0 0 {n} 20" preserveAspectRatio="none" aria-hidden="true">
  {#each values as v, i (i)}
    {@const h = Math.max(0.6, v * 18 * Math.max(0.08, scale))}
    <rect x={i + 0.15} y={10 - h / 2} width="0.7" height={h} />
  {/each}
</svg>

<style>
  .wv {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    fill: currentColor;
    pointer-events: none;
  }
</style>
