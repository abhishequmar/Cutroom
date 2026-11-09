/**
 * The dashboard's copy of the server state, kept live over the WebSocket.
 *
 * The server sends `state` on connect (and on project switch), then a `change`
 * per version and `media` as prep and analysis progress. This store only ever
 * mirrors those messages; edits go to the server over HTTP and come back here
 * through the socket like anyone else's.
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

  start(): () => void {
    if (!hasToken()) {
      this.connection = "no-token";
      return () => {};
    }
    this.#stopped = false;
    this.#connect();
    return () => {
      this.#stopped = true;
      clearTimeout(this.#retryTimer);
      this.#ws?.close();
    };
  }

  #connect(): void {
    const ws = openSocket();
    this.#ws = ws;
    let greeted = false;

    ws.onmessage = (ev) => {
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
        // Versions arrive in order; ignore a repeat of one already seen.
        if (this.timeline && msg.timeline.version < this.timeline.version) return;
        claude.saw(this.timeline, msg.entry, msg.timeline);
        this.timeline = msg.timeline;
        this.undo = msg.undo;
        this.redo = msg.redo;
        const feed = this.activity.filter((e) => e.version !== msg.entry.version);
        feed.push(msg.entry);
        this.activity = feed.length > FEED_LIMIT ? feed.slice(-FEED_LIMIT) : feed;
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

  // Actions. Each sends a request; the result arrives back over the socket.

  async #send<T>(path: string, body: unknown): Promise<T | null> {
    this.busy = true;
    try {
      const result = await api<T>(path, { method: "POST", body: JSON.stringify(body) });
      this.notice = null;
      return result;
    } catch (e) {
      this.notice = e instanceof ApiError ? e.message : "The server didn't answer. Is start.bat still running?";
      return null;
    } finally {
      this.busy = false;
    }
  }

  commands(commands: object[], label?: string) {
    return this.#send<{ created: string[] }>("/commands", { by: "you", commands, ...(label ? { label } : {}) });
  }

  undoLast() {
    return this.#send("/undo", { by: "you" });
  }

  redoLast() {
    return this.#send("/redo", { by: "you" });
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
