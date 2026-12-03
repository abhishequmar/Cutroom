/** Shapes the server sends. JSON is camelCase, matching `server/cutroom/models.py` and `library.py`. */

export type Who = "you" | "claude" | "app";
export type Aspect = "16:9" | "9:16" | "1:1" | "4:5";

export interface Crop {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface Format {
  aspect: Aspect;
  width: number;
  height: number;
  fps: number;
  setBy?: Who | null;
}

export interface Clip {
  id: string;
  source: string;
  in: number;
  out: number;
  crop: Crop;
  /** Playback speed; 0.5 is half-speed slow motion. The server always sends it. */
  speed?: number;
  speech: boolean;
  setBy: Who | null;
}

export interface TrackMix {
  volume: number;
  mute: boolean;
  setBy: Who | null;
}

export interface MusicItem {
  id: string;
  source: string;
  start: number;
  in: number;
  out: number;
  fadeIn: number;
  fadeOut: number;
  setBy: Who | null;
}

export interface Soundtrack {
  id: string;
  volume: number;
  mute: boolean;
  duck: { on: boolean; amountDb: number };
  items: MusicItem[];
  setBy: Who | null;
}

export interface Timeline {
  project: string;
  version: number;
  format: Format;
  sequence: Clip[];
  audio: { clipAudio: TrackMix; soundtracks: Soundtrack[] };
}

export interface Entry {
  version: number;
  kind: "create" | "edit" | "undo" | "redo";
  who: Who;
  label: string;
  at: string;
  target?: number;
  details?: string[];
}

export type MediaKind = "video" | "song";
export type PrepStatus = "queued" | "working" | "ready" | "failed" | "missing";
export type AnalysisStatus = "waiting" | "working" | "ready" | "failed" | "off";

export interface MediaInfo {
  kind: MediaKind;
  duration: number;
  width?: number | null;
  height?: number | null;
  fps?: number | null;
  videoCodec?: string | null;
  bitDepth?: number | null;
  rotation: number;
  hasAudio: boolean;
  audioCodec?: string | null;
  sampleRate?: number | null;
  channels?: number | null;
  bitRate?: number | null;
  created?: string | null;
}

export interface MediaItem {
  id: string;
  kind: MediaKind;
  name: string;
  path: string;
  size: number;
  mtime: number;
  info: MediaInfo | null;
  status: PrepStatus;
  step: string | null;
  progress: number;
  error: string | null;
  prep: { encoder: string; seconds: number; speed: number; note: string | null } | null;
  filmstripFrames: number | null;
  analysis: {
    status: AnalysisStatus;
    step: string | null;
    progress: number;
    error: string | null;
    seconds: number | null;
    speech: boolean | null;
  };
  /** URLs of prepared files that exist, by role: proxy, thumb, filmstrip, peaks, audio… */
  files: Record<string, string>;
  used: string[];
}

export interface Jobs {
  pending: number;
  current: { project: string; media: string } | null;
  /** Exports queued or running. */
  rendering?: number;
  ffmpeg: boolean;
}

export type RenderPreset = "full" | "half";
export type RenderStatus = "queued" | "working" | "done" | "failed" | "cancelled";

/** An export (`server/cutroom/renders.py`). */
export interface Render {
  id: string;
  version: number;
  preset: RenderPreset;
  by: Who;
  status: RenderStatus;
  step: string | null;
  progress: number;
  width: number;
  height: number;
  fps: number;
  duration: number;
  clips: number;
  songs: number;
  name: string | null;
  path: string | null;
  size: number | null;
  encoder: string | null;
  note: string | null;
  error: string | null;
  queuedAt: string;
  startedAt: string | null;
  finishedAt: string | null;
  seconds: number | null;
  speed: number | null;
}

export interface StateMessage {
  type: "state";
  project: string | null;
  timeline: Timeline | null;
  activity: Entry[];
  undo: Entry | null;
  redo: Entry | null;
  media: MediaItem[];
  jobs: Jobs;
  renders: Render[];
}

export interface ChangeMessage {
  type: "change";
  project: string;
  entry: Entry;
  timeline: Timeline;
  undo: Entry | null;
  redo: Entry | null;
}

export interface MediaMessage {
  type: "media";
  project: string;
  items: MediaItem[];
  jobs: Jobs;
}

export interface RendersMessage {
  type: "renders";
  project: string;
  /** Newest first. */
  renders: Render[];
  jobs: Jobs;
}

export type ServerMessage =
  | { type: "hello"; version: string }
  | { type: "ping" }
  | StateMessage
  | ChangeMessage
  | MediaMessage
  | RendersMessage;

export interface FolderListing {
  path: string | null;
  parent: string | null;
  roots: { name: string; path: string }[];
  folders: { name: string; path: string }[];
  files: { name: string; path: string; kind: MediaKind; size: number }[];
}

export interface ImportResult {
  added: MediaItem[];
  alreadyInBin: string[];
  skipped: { path: string; reason: string }[];
}

/** A row of `GET /analysis`. Fields beyond `status` appear once the analysis is ready. */
export interface Overview {
  id: string;
  kind: MediaKind;
  name: string;
  duration: number | null;
  status: AnalysisStatus;
  // Videos
  speech?: boolean;
  scenes?: number;
  words?: number;
  opening?: string;
  // Songs
  tempo?: number;
  bars?: number;
}
