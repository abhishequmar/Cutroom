<script lang="ts">
  import { onMount } from "svelte";
  import { api, ApiError, hasToken, openSocket, startMediaSession, type Health } from "./lib/api";

  type Check = { state: "pending" | "ok" | "fail"; detail: string };

  let server = $state<Check>({ state: "pending", detail: "Checking…" });
  let live = $state<Check>({ state: "pending", detail: "Connecting…" });

  onMount(() => {
    if (!hasToken()) {
      server = { state: "fail", detail: "No session key. Open Cutroom from start.bat." };
      live = { state: "fail", detail: "Needs the session key." };
      return;
    }

    api<Health>("/health")
      .then((h) => {
        server = { state: "ok", detail: `Version ${h.version}` };
        return startMediaSession();
      })
      .catch((e) => {
        const msg = e instanceof ApiError ? e.message : "The server isn't reachable. Is start.bat still running?";
        server = { state: "fail", detail: msg };
      });

    const ws = openSocket();
    ws.onmessage = (ev) => {
      try {
        if (JSON.parse(ev.data).type === "hello") live = { state: "ok", detail: "Connected" };
      } catch {
        /* ignore malformed messages */
      }
    };
    ws.onclose = () => {
      if (live.state !== "ok") live = { state: "fail", detail: "Refused. Restart start.bat and use its link." };
      else live = { state: "fail", detail: "Disconnected. Reload once the server is running." };
    };
    return () => ws.close();
  });
</script>

<main>
  <div class="brand"><span class="dot" aria-hidden="true"></span>Cutroom</div>
  <h1>{server.state === "ok" ? "Cutroom is running" : server.state === "pending" ? "Starting Cutroom…" : "Cutroom can't connect"}</h1>
  <p class="lede">The editor is being built milestone by milestone. This page confirms the local server and live updates work.</p>

  <dl>
    <div>
      <dt>Server</dt>
      <dd class={server.state}><span class="pill">{server.state === "ok" ? "Running" : server.state === "pending" ? "…" : "Problem"}</span>{server.detail}</dd>
    </div>
    <div>
      <dt>Live updates</dt>
      <dd class={live.state}><span class="pill">{live.state === "ok" ? "Ready" : live.state === "pending" ? "…" : "Problem"}</span>{live.detail}</dd>
    </div>
  </dl>
</main>

<style>
  main {
    max-width: 40rem;
    margin: 0 auto;
    padding: 64px max(16px, env(safe-area-inset-left, 0px)) 48px;
    display: grid;
    gap: 16px;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 8px;
    font-weight: 700;
    letter-spacing: 0.02em;
  }
  .dot {
    width: 10px;
    height: 10px;
    border-radius: 50%;
    background: var(--you);
  }
  h1 {
    margin: 0;
    font-size: 2rem;
    line-height: 1.2;
  }
  .lede {
    margin: 0;
    color: var(--muted);
  }
  dl {
    margin: 8px 0 0;
    display: grid;
    gap: 8px;
  }
  dl > div {
    display: grid;
    grid-template-columns: 8rem minmax(0, 1fr);
    gap: 12px;
    align-items: center;
    padding: 12px 14px;
    background: var(--panel);
    border: 1px solid var(--line);
    border-radius: 8px;
  }
  dt {
    color: var(--muted);
    font: 500 0.75rem var(--mono);
    letter-spacing: 0.08em;
    text-transform: uppercase;
  }
  dd {
    margin: 0;
    display: flex;
    gap: 10px;
    align-items: center;
    flex-wrap: wrap;
  }
  .pill {
    font: 600 0.7rem/1 var(--mono);
    text-transform: uppercase;
    letter-spacing: 0.06em;
    padding: 4px 7px;
    border-radius: 4px;
    background: var(--panel-2);
    color: var(--muted);
  }
  .ok .pill {
    color: var(--ok);
  }
  .fail .pill {
    color: var(--warn);
  }
  @media (max-width: 480px) {
    dl > div {
      grid-template-columns: minmax(0, 1fr);
    }
  }
</style>
