// HTTP and WebSocket client for the API in SPEC section 7.
import type { ChorusEvent } from './state/types.gen';

export type ChatMode = 'mock' | 'live';

export interface Config {
  live_available: boolean;
  router_model: string;
  agent_model: string;
  /** Present and true when the server can simulate co-workers (Alice, Bob, ...). */
  coworkers_available?: boolean;
  coworker_model?: string;
  /** `simulated`: the numbers are made up. `none`: no market-data key is configured. */
  market_data?: 'live' | 'simulated' | 'none' | (string & {});
  /** The server's settings (KEEP_ALIVE_S, MAX_ACTIVE_THREADS_PER_CHAT, ...). */
  defaults: Record<string, unknown>;
}

export interface ScenarioInfo {
  name: string;
  description: string;
  people: string[];
  duration_s: number;
  live_ok: boolean;
}

export interface TraceInfo {
  name: string;
  scenario: string;
  tag: string;
  events: number;
  duration_s: number;
}

export interface TraceFile {
  name: string;
  scenario: string;
  tag: string;
  events: ChorusEvent[];
}

/** How chatty the simulated co-workers are. */
export type CoworkerLevel = 'off' | 'low' | 'high';

export interface CoworkersInfo {
  activity: CoworkerLevel;
  names: string[];
  available: boolean;
}

/** A failed request; `status` is the HTTP status (404 for a chat that is gone). */
export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const j = (await res.json()) as { detail?: unknown };
      if (j.detail) detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail);
    } catch {
      /* not JSON: keep the status line */
    }
    throw new ApiError(detail, res.status);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export const api = {
  config: () => request<Config>('GET', '/api/config'),
  scenarios: () => request<ScenarioInfo[]>('GET', '/api/scenarios'),
  traces: () => request<TraceInfo[]>('GET', '/api/traces'),
  trace: (name: string) => request<TraceFile>('GET', `/api/traces/${encodeURIComponent(name)}`),
  createChat: (mode: ChatMode, overrides?: Record<string, unknown>) =>
    request<{ chat_id: string }>('POST', '/api/chats', overrides ? { mode, overrides } : { mode }),
  /** The user view's chat: no overrides, optionally with simulated co-workers. */
  createUserChat: (mode: ChatMode, coworkers?: CoworkerLevel) =>
    request<{ chat_id: string }>('POST', '/api/chats', coworkers ? { mode, coworkers } : { mode }),
  deleteChat: (chatId: string) => request<void>('DELETE', `/api/chats/${encodeURIComponent(chatId)}`),
  coworkers: (chatId: string) => request<CoworkersInfo>('GET', `/api/chats/${encodeURIComponent(chatId)}/coworkers`),
  setCoworkers: (chatId: string, activity: CoworkerLevel) =>
    request<CoworkersInfo>('PUT', `/api/chats/${encodeURIComponent(chatId)}/coworkers`, { activity }),
  /** `broadcast` ("also send to the channel") only means something on a thread reply. */
  postMessage: (chatId: string, sender: string, text: string, replyTo: number | null, broadcast = false) =>
    request<{ seq: number; eid: number }>(
      'POST',
      `/api/chats/${encodeURIComponent(chatId)}/messages`,
      replyTo === null ? { sender, text } : { sender, text, reply_to: replyTo, ...(broadcast ? { broadcast: true } : {}) },
    ),
  runScenario: (name: string, body: { mode: ChatMode; speed?: number; serial?: boolean }) =>
    request<{ chat_id: string }>('POST', `/api/scenarios/${encodeURIComponent(name)}/run`, body),
  killAgent: (chatId: string, agentId: string) =>
    request<void>('POST', `/api/chats/${encodeURIComponent(chatId)}/agents/${encodeURIComponent(agentId)}/kill`),
};

export type SocketStatus = 'connecting' | 'open' | 'reconnecting' | 'closed';

/** Close code the server uses for a chat it does not know (see api/ws.py). */
const UNKNOWN_CHAT = 4404;

export interface SocketExtras {
  /** A JSON frame that is not an event (no eid), e.g. {"type":"typing","sender":"Alice","on":true}. */
  onFrame?: (frame: Record<string, unknown>) => void;
  /** The server does not know this chat; the socket has stopped reconnecting. */
  onGone?: () => void;
}

const BACKOFF_MIN_MS = 500;
const BACKOFF_MAX_MS = 5000;

/**
 * One chat's event feed. On disconnect it reconnects with since=<last eid seen>,
 * backing off from 0.5 s to 5 s, and drops any event with eid at most the last seen.
 */
export class ChatSocket {
  private ws: WebSocket | null = null;
  private lastEid: number;
  private backoff = BACKOFF_MIN_MS;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private closed = false;

  constructor(
    private chatId: string,
    since: number,
    private onEvent: (ev: ChorusEvent) => void,
    private onStatus: (s: SocketStatus) => void,
    private extras: SocketExtras = {},
  ) {
    this.lastEid = since;
    this.open(false);
  }

  private url(): string {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    return `${proto}//${location.host}/ws/chats/${encodeURIComponent(this.chatId)}?since=${this.lastEid}`;
  }

  private open(retry: boolean) {
    if (this.closed) return;
    this.onStatus(retry ? 'reconnecting' : 'connecting');
    const ws = new WebSocket(this.url());
    this.ws = ws;
    ws.onopen = () => {
      if (this.ws !== ws) return;
      this.backoff = BACKOFF_MIN_MS;
      this.onStatus('open');
    };
    ws.onmessage = (e) => {
      if (this.ws !== ws || typeof e.data !== 'string') return;
      let ev: ChorusEvent;
      try {
        ev = JSON.parse(e.data) as ChorusEvent;
      } catch {
        return;
      }
      if (typeof ev?.eid !== 'number' || typeof ev.type !== 'string') {
        // Not an event: a ping, or a transient frame such as "typing".
        if (ev && typeof ev === 'object') this.extras.onFrame?.(ev as unknown as Record<string, unknown>);
        return;
      }
      if (ev.eid <= this.lastEid) return;
      this.lastEid = ev.eid;
      this.onEvent(ev);
    };
    ws.onclose = (e) => {
      if (this.ws !== ws || this.closed) return;
      this.ws = null;
      if (e?.code === UNKNOWN_CHAT && this.extras.onGone) {
        this.closed = true;
        this.onStatus('closed');
        this.extras.onGone();
        return;
      }
      this.onStatus('reconnecting');
      this.timer = setTimeout(() => this.open(true), this.backoff);
      this.backoff = Math.min(this.backoff * 2, BACKOFF_MAX_MS);
    };
    ws.onerror = () => ws.close();
  }

  close() {
    this.closed = true;
    if (this.timer) clearTimeout(this.timer);
    const ws = this.ws;
    this.ws = null;
    ws?.close();
    this.onStatus('closed');
  }
}
