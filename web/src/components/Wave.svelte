<script lang="ts">
  import { bars } from "../lib/peaks";

  let { url, count = 48 }: { url: string | undefined; count?: number } = $props();

  let values = $state<number[]>([]);

  $effect(() => {
    const u = url;
    if (!u) {
      values = [];
      return;
    }
    let live = true;
    bars(u, count).then((v) => {
      if (live) values = v;
    });
    return () => {
      live = false;
    };
  });
</script>

<svg class="wv" viewBox="0 0 {count} 20" preserveAspectRatio="none" aria-hidden="true">
  {#each values as v, i (i)}
    {@const h = Math.max(1, v * 18)}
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
