/**
 * Session token handling and the API client.
 *
 * start.bat opens the dashboard at `/#token=…`. The token is moved into
 * sessionStorage and removed from the address bar straight away, so it never
 * appears in history or copied links. Every API call sends it in a header;
 * the WebSocket sends it as its second subprotocol.
 */

const STORAGE_KEY = "cutroom.token";
const TOKEN_HEADER = "X-Cutroom-Token";
const WS_SUBPROTOCOL = "cutroom";

let token: string | null = null;

export function initToken(): string | null {
  const match = location.hash.match(/(?:^#|&)token=([^&]+)/);
  if (match) {
    token = decodeURIComponent(match[1]);
    try {
      sessionStorage.setItem(STORAGE_KEY, token);
    } catch {
      /* storage blocked: keep it in memory for this page */
    }
    history.replaceState(null, "", location.pathname + location.search);
    return token;
  }
  try {
    token = sessionStorage.getItem(STORAGE_KEY);
  } catch {
    token = null;
  }
  return token;
}

export function hasToken(): boolean {
  return token !== null && token !== "";
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (token) headers.set(TOKEN_HEADER, token);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");

  const res = await fetch(`/api${path}`, { ...init, headers });
  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (body && typeof body.error === "string") message = body.error;
    } catch {
      /* keep the generic message */
    }
    throw new ApiError(res.status, message);
  }
  return (await res.json()) as T;
}

/**
 * Trade the token for the media cookie, so <video> and <img> can load proxies,
 * thumbnails and waveforms from /media (they can't send the token header).
 */
export function startMediaSession(): Promise<unknown> {
  return api("/session", { method: "POST" });
}

export function openSocket(): WebSocket {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return new WebSocket(`${scheme}://${location.host}/api/ws`, [WS_SUBPROTOCOL, token ?? ""]);
}

export interface Health {
  status: string;
  app: string;
  version: string;
}
