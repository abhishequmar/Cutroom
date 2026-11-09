<script lang="ts">
  import { live } from "../lib/live.svelte";
  import { clockTime } from "../lib/format";

  const WHO = { you: "You", claude: "Claude", app: "App" } as const;

  const feed = $derived([...live.activity].reverse());
  const newest = $derived(feed[0]?.version);
</script>

<section class="feed" aria-label="Activity">
  <div class="phead"><span>Activity</span><span class="count">newest first</span></div>
  {#if feed.length === 0}
    <p class="empty">Edits from you, Claude and the app show up here as they happen.</p>
  {:else}
    <ol aria-live="polite">
      {#each feed as e (e.version)}
        <li class:fresh={e.version === newest} class:undone={e.kind === "undo"}>
          <span class="who {e.who}">{WHO[e.who]}</span>
          <span class="text">
            {e.label}
            {#if e.details && e.details.length > 1}
              <ul class="details">
                {#each e.details as d, i (i)}<li>{d}</li>{/each}
              </ul>
            {/if}
          </span>
          <span class="ft">v{e.version} · {clockTime(e.at)}</span>
        </li>
      {/each}
    </ol>
  {/if}
</section>

<style>
  .feed {
    display: flex;
    flex-direction: column;
    min-height: 0;
    flex: 1;
  }
  .empty {
    padding: 0 12px 12px;
    font-size: 0.8rem;
    color: var(--muted);
  }
  ol {
    list-style: none;
    margin: 0;
    padding: 0 12px 12px;
    overflow: auto;
    display: grid;
    gap: 10px;
    align-content: start;
    min-height: 0;
  }
  ol > li {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    gap: 4px 8px;
    font-size: 0.79rem;
    line-height: 1.45;
  }
  .fresh .text {
    animation: arrive 1.6s ease-out;
  }
  @keyframes arrive {
    from {
      color: var(--claude);
    }
  }
  .undone .text {
    color: var(--muted);
  }
  .who {
    align-self: start;
    margin-top: 2px;
  }
  .text {
    overflow-wrap: anywhere;
  }
  .details {
    margin: 2px 0 0;
    padding-left: 14px;
    color: var(--muted);
    font-size: 0.74rem;
  }
  .ft {
    grid-column: 2;
    font: 0.66rem var(--mono);
    color: var(--muted);
  }
  @media (max-width: 980px) {
    ol {
      max-height: 280px;
    }
  }
</style>
