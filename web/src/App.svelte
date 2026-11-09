<script lang="ts">
  import { onMount } from "svelte";
  import { live } from "./lib/live.svelte";
  import { ui } from "./lib/ui.svelte";
  import ActivityFeed from "./components/ActivityFeed.svelte";
  import AppBar from "./components/AppBar.svelte";
  import FolderPicker from "./components/FolderPicker.svelte";
  import FrameCheck from "./components/FrameCheck.svelte";
  import { frameBox } from "./lib/framebox.svelte";
  import { player } from "./lib/player/player.svelte";
  import Inspector from "./components/Inspector.svelte";
  import MediaBin from "./components/MediaBin.svelte";
  import TimelineView from "./components/TimelineView.svelte";
  import Viewer from "./components/Viewer.svelte";

  onMount(() => {
    const stop = live.start();
    // Leaving the tab (or the laptop sleeping) pauses playback: the audio clock stops while
    // hidden, and coming back to a player that jumped or stalled is worse than a paused one.
    const hidden = () => {
      if (document.visibilityState === "hidden") player.pause();
    };
    document.addEventListener("visibilitychange", hidden);
    return () => {
      document.removeEventListener("visibilitychange", hidden);
      stop();
    };
  });

  // Forget a selection that left the bin (project switch, or it was never there).
  $effect(() => {
    if (ui.selected && !live.media[ui.selected]) ui.selected = null;
  });

  // A crop in flight or a still on screen belongs to the project it came from.
  $effect(() => {
    void live.project;
    frameBox.reset();
  });

  $effect(() => {
    document.title = live.project ? `${live.project} · Cutroom` : "Cutroom";
  });
</script>

{#if live.connection === "no-token" || live.connection === "refused"}
  <main class="blocked">
    <div class="brand"><span class="dot" aria-hidden="true"></span>Cutroom</div>
    <h1>Cutroom can't connect</h1>
    {#if live.connection === "no-token"}
      <p>This page has no session key. Open Cutroom from <code>start.bat</code>, which opens the right link.</p>
    {:else}
      <p>
        The server refused this page's session key. Cutroom makes a new key each time it starts, so use the link
        <code>start.bat</code> opened, or run it again.
      </p>
    {/if}
  </main>
{:else}
  <div class="app">
    <AppBar />
    {#if live.connection === "reconnecting"}
      <div class="banner warn" role="status">Lost the connection to Cutroom. Reconnecting…</div>
    {/if}
    {#if live.notice}
      <div class="banner bad" role="alert">
        <span>{live.notice}</span>
        <button class="btn sm" type="button" onclick={() => live.dismiss()}>Dismiss</button>
      </div>
    {/if}
    <div class="grid">
      <MediaBin />
      <Viewer />
      <aside class="side" aria-label="Inspector and activity">
        <Inspector />
        <ActivityFeed />
      </aside>
      <TimelineView />
    </div>
  </div>
  <FolderPicker />
  <FrameCheck />
{/if}

<style>
  .app {
    height: 100vh;
    display: flex;
    flex-direction: column;
    background: var(--panel);
  }
  .grid {
    flex: 1;
    display: grid;
    grid-template-columns: 260px minmax(0, 1fr) 300px;
    grid-template-rows: minmax(0, 1fr) auto;
    grid-template-areas:
      "bin view side"
      "tl tl tl";
    min-height: 0;
    min-width: 0;
  }
  .side {
    grid-area: side;
    border-left: 1px solid var(--line);
    min-width: 0;
    min-height: 0;
    display: flex;
    flex-direction: column;
    overflow: hidden;
  }
  .banner {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 6px 14px;
    font-size: 0.82rem;
    border-bottom: 1px solid var(--line);
  }
  .banner.warn {
    background: var(--you-soft);
    color: var(--you);
  }
  .banner.bad {
    background: var(--warn-soft);
    color: var(--warn);
  }
  @media (max-width: 980px) {
    .app {
      height: auto;
      min-height: 100vh;
    }
    .grid {
      grid-template-columns: minmax(0, 1fr);
      grid-template-rows: none;
      grid-template-areas: "view" "tl" "side" "bin";
    }
    .side {
      border: 0;
      border-top: 1px solid var(--line);
    }
  }

  .blocked {
    max-width: 40rem;
    margin: 0 auto;
    padding: 64px 16px 48px;
    display: grid;
    gap: 16px;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 700;
  }
  .dot {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: var(--you);
  }
  h1 {
    margin: 0;
    font: 700 2rem/1.2 var(--display);
  }
  code {
    font-family: var(--mono);
    background: var(--panel-2);
    padding: 1px 5px;
    border-radius: 4px;
  }
</style>
