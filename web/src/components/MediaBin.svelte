<script lang="ts">
  import { live } from "../lib/live.svelte";
  import { ui } from "../lib/ui.svelte";
  import { codecLabel, resLabel, secs } from "../lib/format";
  import { itemStatus } from "../lib/status";
  import type { MediaItem } from "../lib/types";
  import Wave from "./Wave.svelte";

  const items = $derived(ui.binTab === "video" ? live.videos : live.songs);
  const countLabel = $derived(
    ui.binTab === "video"
      ? `${live.videos.length} ${live.videos.length === 1 ? "clip" : "clips"}`
      : `${live.songs.length} ${live.songs.length === 1 ? "song" : "songs"}`,
  );

  function detail(m: MediaItem): string {
    const i = m.info;
    if (!i) return m.name;
    if (m.kind === "video") {
      return [resLabel(m), codecLabel(i.videoCodec), secs(i.duration)].filter(Boolean).join(" · ");
    }
    const tempo = live.overview[m.id]?.tempo;
    return [secs(i.duration), tempo ? `${Math.round(tempo)} BPM` : null].filter(Boolean).join(" · ");
  }
</script>

<aside class="bin" aria-label="Media bin">
  <div class="phead">
    <span>Media bin</span><span class="count">{countLabel}</span>
  </div>
  <div class="bintabs">
    <div class="seg" role="group" aria-label="Media type">
      <button type="button" class:on={ui.binTab === "video"} onclick={() => (ui.binTab = "video")}>
        Video <span class="n">{live.videos.length}</span>
      </button>
      <button type="button" class:on={ui.binTab === "song"} onclick={() => (ui.binTab = "song")}>
        Music <span class="n">{live.songs.length}</span>
      </button>
    </div>
    <button
      class="btn sm"
      type="button"
      disabled={!live.project || live.connection !== "live"}
      onclick={() => (ui.importing = true)}>Import…</button
    >
  </div>

  {#if items.length === 0}
    <p class="empty">
      {#if !live.project}
        Open or create a project to start a bin.
      {:else if ui.binTab === "video"}
        No clips yet. Import a folder of footage to start.
      {:else}
        No songs yet. Import music files from a folder.
      {/if}
    </p>
  {:else}
    <ul class="list">
      {#each items as m (m.id)}
        {@const uses = live.used.get(m.id)?.length ?? 0}
        {@const st = itemStatus(m, uses)}
        <li class="binitem" class:sel={ui.selected === m.id}>
          <button type="button" class="pick" onclick={() => (ui.selected = m.id)} title={m.path}>
            {#if m.kind === "video"}
              <span class="thumb">
                {#if m.files.thumb}<img src={m.files.thumb} alt="" loading="lazy" decoding="async" />{/if}
                {#if live.overview[m.id]?.speech}<span class="tag">Speech</span>{/if}
              </span>
            {:else}
              <span class="thumb sthumb"><Wave url={m.files.peaks} /></span>
            {/if}
            <span class="bmeta">
              <span class="bname">{m.name}</span>
              <span class="bfile">{m.id} · {detail(m)}</span>
              <span class="bstat {st.tone}">{st.text}</span>
              {#if st.progress !== undefined}
                <span class="bar" aria-hidden="true"><i style="width: {st.progress * 100}%"></i></span>
              {/if}
            </span>
          </button>
          {#if st.retry}
            <button class="btn sm retry" type="button" onclick={() => live.retry(m.id)}>Retry</button>
          {/if}
        </li>
      {/each}
    </ul>
  {/if}
</aside>

<style>
  .bin {
    grid-area: bin;
    border-right: 1px solid var(--line);
    min-width: 0;
    min-height: 0;
    display: flex;
    flex-direction: column;
  }
  .bintabs {
    padding: 0 12px 8px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
  }
  .n {
    opacity: 0.6;
  }
  .empty {
    padding: 8px 12px;
    font-size: 0.8rem;
    color: var(--muted);
  }
  .list {
    list-style: none;
    margin: 0;
    padding: 0 8px 10px;
    overflow: auto;
    display: grid;
    gap: 4px;
    align-content: start;
    min-height: 0;
  }
  .binitem {
    border: 1px solid transparent;
    border-radius: 6px;
    display: grid;
    gap: 4px;
  }
  .binitem:hover {
    background: var(--panel-2);
  }
  .binitem.sel {
    border-color: var(--line);
    background: var(--panel-2);
  }
  .pick {
    display: grid;
    grid-template-columns: 64px minmax(0, 1fr);
    gap: 9px;
    width: 100%;
    text-align: left;
    background: none;
    border: 0;
    padding: 6px;
    cursor: pointer;
  }
  .thumb {
    position: relative;
    display: block;
    width: 64px;
    aspect-ratio: 16 / 9;
    border-radius: 3px;
    overflow: hidden;
    background: var(--stage);
  }
  .thumb img {
    width: 100%;
    height: 100%;
    object-fit: cover;
    display: block;
  }
  .tag {
    position: absolute;
    right: 2px;
    bottom: 2px;
    font: 600 0.5rem/1 var(--mono);
    letter-spacing: 0.04em;
    text-transform: uppercase;
    padding: 2px 3px;
    border-radius: 2px;
    background: rgba(5, 6, 10, 0.75);
    color: #e7e9ee;
  }
  .sthumb {
    color: var(--m1);
    background: color-mix(in srgb, var(--m1) 16%, transparent);
  }
  .bmeta {
    display: grid;
    gap: 1px;
    min-width: 0;
  }
  .bname {
    font-size: 0.82rem;
    font-weight: 500;
    line-height: 1.3;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .bfile,
  .bstat {
    font: 0.68rem/1.4 var(--mono);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    color: var(--muted);
  }
  .bstat {
    font-size: 0.66rem;
  }
  .bstat.unused {
    color: var(--you);
  }
  .bstat.work {
    color: var(--claude);
  }
  .bstat.bad {
    color: var(--warn);
    white-space: normal;
  }
  .bar {
    color: var(--claude);
    margin-top: 3px;
  }
  .retry {
    justify-self: start;
    margin: 0 6px 6px 79px;
  }
  @media (max-width: 980px) {
    .bin {
      border: 0;
      border-top: 1px solid var(--line);
    }
    .list {
      grid-template-columns: repeat(auto-fill, minmax(min(210px, 100%), 1fr));
    }
  }
</style>
