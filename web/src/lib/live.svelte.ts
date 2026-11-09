/**
 * The dashboard's copy of the server state, kept live over the WebSocket.
 *
 * The server sends `state` on connect (and on project switch), then a `change`
 * per version and `media` as prep and analysis progress. This store only ever
 * mirrors those messages; edits go to the server over HTTP and come back here
 * through the socket like anyone else's. The HTTP answer to an edit is applied
 * too (it is the same change), so an edit never hangs on a socket that died.
 *
 * Staying connected through a sleeping laptop: the server pings every 15 s, so a
 * socket that has heard nothing for `STALE_MS` is dead and is replaced. Waking up
 * (the tab shown again, the network back) checks straight away instead of waiting
 * for a timer the browser throttled while the tab was hidden.
 */

import { api, ApiError, hasToken, openSocket, startMediaSession } from "./api";
import { claude } from "./claude.svelte";
import { byMediaId, usage } from "./format";
import type {
  Entry,
  ImportResult,
  Jobs,
  MediaItem,
  Overview,
  Render,
  RenderPreset,
  ServerMessage,
  Timeline,
} from "./types";

export type Connection = "connecting" | "live" | "reconnecting" | "refused" | "no-token";

const FEED_LIMIT = 200;
const RETRY_MS = [1000, 2000, 4000, 8000];
/** No message (not even a ping) for this long means the socket is dead. */
const STALE_MS = 40_000;
/** Shown again after a while away: check sooner, since pings come every 15 s. */
const WAKE_STALE_MS = 20_000;
const WATCH_MS = 5_000;

/** The answer to POST /commands, /undo and /redo: the same change the socket broadcasts. */
interface ChangeResult {
  project: string;
  entry: Entry;
  timeline: Timeline;
  undo: Entry | null;
  redo: Entry | null;
}

class Live {
  connection = $state<Connection>("connecting");
  project = $state<string | null>(null);
  projects = $state.raw<string[]>([]);
  timeline = $state.raw<Timeline | null>(null);
  /** Oldest first, as the server sends it. */
  activity = $state.raw<Entry[]>([]);
  undo = $state.raw<Entry | null>(null);
  redo = $state.raw<Entry | null>(null);
  media = $state.raw<Record<string, MediaItem>>({});
  jobs = $state.raw<Jobs | null>(null);
  /** Exports of this project, newest first. */
  renders = $state.raw<Render[]>([]);
  /** One line of analysis per media ID (tempo, opening words), fetched when analyses finish. */
  overview = $state.raw<Record<string, Overview>>({});
  /** The latest refused request, shown until dismissed or replaced. */
  notice = $state<string | null>(null);
  busy = $state(false);

  videos = $derived(Object.values(this.media).filter((m) => m.kind === "video").sort(byMediaId));
  songs = $derived(Object.values(this.media).filter((m) => m.kind === "song").sort(byMediaId));
  /** Media ID → timeline IDs using it, from the timeline itself so it is never stale. */
  used = $derived(usage(this.timeline));

  #ws: WebSocket | null = null;
  #retries = 0;
  #retryTimer: ReturnType<typeof setTimeout> | undefined;
  #stopped = false;
  #analysed = "";
  #lastHeard = 0;

  start(): () => void {
    if (!hasToken()) {
      this.connection = "no-token";
      return () => {};
    }
    this.#stopped = false;
    this.#connect();
    const watch = setInterval(() => this.#check(STALE_MS), WATCH_MS);
    const wake = () => {
      if (document.visibilityState === "visible") this.#check(WAKE_STALE_MS);
    };
    const online = () => this.#check(0);
    // The browser knows it lost the network: say so now rather than after STALE_MS.
    const offline = () => {
      if (this.connection === "live") this.#reconnectNow();
    };
    document.addEventListener("visibilitychange", wake);
    window.addEventListener("pageshow", wake);
    window.addEventListener("online", online);
    window.addEventListener("offline", offline);
    return () => {
      this.#stopped = true;
      clearTimeout(this.#retryTimer);
      clearInterval(watch);
      document.removeEventListener("visibilitychange", wake);
      window.removeEventListener("pageshow", wake);
      window.removeEventListener("online", online);
      window.removeEventListener("offline", offline);
      this.#ws?.close();
    };
  }

  /** Replace a socket that has gone quiet, or retry now if we are already waiting to. */
  #check(staleMs: number): void {
    if (this.#stopped || this.connection === "refused" || this.connection === "no-token") return;
    if (this.connection === "reconnecting") {
      if (staleMs < STALE_MS) this.#reconnectNow();
      return;
    }
    if (this.connection === "live" && performance.now() - this.#lastHeard > staleMs) this.#reconnectNow();
  }

  #reconnectNow(): void {
    const old = this.#ws;
    this.#ws = null;
    if (old) {
      old.onclose = null;
      old.onmessage = null;
      try {
        old.close();
      } catch {
        /* already closed */
      }
    }
    clearTimeout(this.#retryTimer);
    this.#retries = 0;
    this.connection = "reconnecting";
    this.#connect();
  }

  #connect(): void {
    const ws = openSocket();
    this.#ws = ws;
    let greeted = false;

    ws.onmessage = (ev) => {
      this.#lastHeard = performance.now();
      let msg: ServerMessage;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      if (msg.type === "hello") {
        greeted = true;
        this.#retries = 0;
        this.connection = "live";
        startMediaSession().catch(() => {});
        return;
      }
      if (msg.type === "ping") return;
      this.#apply(msg);
    };

    ws.onclose = () => {
      if (this.#stopped || this.#ws !== ws) return;
      this.#ws = null;
      if (greeted) {
        this.connection = "reconnecting";
        this.#retry();
        return;
      }
      // Closed before the hello: either the server is down or it refused our token.
      api("/health")
        .then(() => {
          // The server answers HTTP with our token but refused the socket: try again shortly.
          this.connection = "reconnecting";
          this.#retry();
        })
        .catch((e) => {
          if (e instanceof ApiError && (e.status === 401 || e.status === 403)) {
            this.connection = "refused";
          } else {
            this.connection = "reconnecting";
            this.#retry();
          }
        });
    };
  }

  #retry(): void {
    const wait = RETRY_MS[Math.min(this.#retries, RETRY_MS.length - 1)];
    this.#retries += 1;
    clearTimeout(this.#retryTimer);
    this.#retryTimer = setTimeout(() => this.#connect(), wait);
  }

  #apply(msg: ServerMessage): void {
    switch (msg.type) {
      case "state": {
        const switched = msg.project !== this.project;
        this.project = msg.project;
        this.timeline = msg.timeline;
        this.activity = msg.activity;
        this.undo = msg.undo;
        this.redo = msg.redo;
        this.media = Object.fromEntries(msg.media.map((m) => [m.id, m]));
        this.jobs = msg.jobs;
        this.renders = msg.renders ?? [];
        if (switched || this.projects.length === 0) this.refreshProjects();
        if (switched) {
          this.overview = {};
          claude.reset();
        }
        this.#refreshOverview();
        break;
      }
      case "change": {
        if (msg.project !== this.project) return;
        // Versions arrive in order; ignore one already seen (the HTTP answer may have brought it first).
        if (this.timeline && msg.timeline.version <= this.timeline.version) return;
        const skipped = this.timeline && msg.timeline.version > this.timeline.version + 1 ? this.timeline.version : null;
        claude.saw(this.timeline, msg.entry, msg.timeline);
        this.timeline = msg.timeline;
        this.undo = msg.undo;
        this.redo = msg.redo;
        const feed = this.activity.filter((e) => e.version !== msg.entry.version);
        feed.push(msg.entry);
        this.activity = feed.length > FEED_LIMIT ? feed.slice(-FEED_LIMIT) : feed;
        if (skipped !== null) this.#fillActivity(skipped);
        break;
      }
      case "media": {
        this.jobs = msg.jobs;
        if (msg.project !== this.project) return;
        const next = { ...this.media };
        for (const item of msg.items) next[item.id] = item;
        this.media = next;
        this.#refreshOverview();
        break;
      }
      case "renders": {
        this.jobs = msg.jobs;
        if (msg.project !== this.project) return;
        this.renders = msg.renders;
        break;
      }
    }
  }

  /** Fetch the analysis overview again when the set of finished analyses changes. */
  #refreshOverview(): void {
    const ready = Object.values(this.media)
      .filter((m) => m.analysis.status === "ready")
      .map((m) => m.id)
      .sort()
      .join(",");
    const key = `${this.project}:${ready}`;
    if (key === this.#analysed) return;
    this.#analysed = key;
    if (!ready) return;
    api<{ media: Overview[] }>("/analysis")
      .then((r) => {
        this.overview = Object.fromEntries(r.media.map((o) => [o.id, o]));
      })
      .catch(() => {});
  }

  /** Fetch activity entries a jump in versions skipped (an edit answered before the socket caught up). */
  #fillActivity(since: number): void {
    const project = this.project;
    api<{ activity: Entry[] }>(`/activity?since=${since}`)
      .then((r) => {
        if (this.project !== project) return;
        const seen = new Set(this.activity.map((e) => e.version));
        const feed = [...this.activity, ...r.activity.filter((e) => !seen.has(e.version))];
        feed.sort((a, b) => a.version - b.version);
        this.activity = feed.length > FEED_LIMIT ? feed.slice(-FEED_LIMIT) : feed;
      })
      .catch(() => {});
  }

  /** Apply an edit's HTTP answer straight away; the socket's copy of it is then ignored. */
  #applyResult(result: ChangeResult | null): void {
    if (result && result.timeline && result.entry) this.#apply({ type: "change", ...result });
  }

  // Actions. Each sends a request; the result arrives back over the socket (edits also apply their answer).

  async #send<T>(path: string, body: unknown): Promise<T | null> {
    this.busy = true;
    try {
      const result = await api<T>(path, { method: "POST", body: JSON.stringify(body) });
      this.notice = null;
      return result;
    } catch (e) {
      this.notice =
        e instanceof ApiError
          ? e.message
          : "Cutroom didn't answer, so nothing was changed. Check that start.bat is still running, then try again.";
      return null;
    } finally {
      this.busy = false;
    }
  }

  /** The project being edited goes with each edit, so it can't land on a project opened in the meantime. */
  #here(): { project?: string } {
    return this.project ? { project: this.project } : {};
  }

  async commands(commands: object[], label?: string) {
    const result = await this.#send<ChangeResult & { created: string[] }>("/commands", {
      by: "you",
      commands,
      ...(label ? { label } : {}),
      ...this.#here(),
    });
    this.#applyResult(result);
    return result;
  }

  async undoLast() {
    const result = await this.#send<ChangeResult>("/undo", { by: "you", ...this.#here() });
    this.#applyResult(result);
    return result;
  }

  async redoLast() {
    const result = await this.#send<ChangeResult>("/redo", { by: "you", ...this.#here() });
    this.#applyResult(result);
    return result;
  }

  retry(mediaId: string) {
    return this.#send(`/media/${encodeURIComponent(mediaId)}/retry`, {});
  }

  importPaths(paths: string[], recursive: boolean) {
    return this.#send<ImportResult>("/media/import", { paths, recursive });
  }

  queueRender(preset: RenderPreset) {
    return this.#send<Render>("/renders", { by: "you", preset });
  }

  cancelRender(id: string) {
    return this.#send<Render>(`/renders/${encodeURIComponent(id)}/cancel`, { by: "you" });
  }

  revealRender(id: string) {
    return this.#send<Render>(`/renders/${encodeURIComponent(id)}/reveal`, {});
  }

  openProject(name: string) {
    return this.#send("/projects/open", { name });
  }

  async createProject(name: string): Promise<boolean> {
    const ok = (await this.#send("/projects", { name, by: "you" })) !== null;
    if (ok) this.refreshProjects();
    return ok;
  }

  refreshProjects(): void {
    api<{ projects: string[] }>("/projects")
      .then((r) => {
        this.projects = r.projects;
      })
      .catch(() => {});
  }

  dismiss(): void {
    this.notice = null;
  }
}

export const live = new Live();
