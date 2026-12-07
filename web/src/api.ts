// HTTP and WebSocket client for the API in SPEC section 7.
import type { ChorusEvent } from './state/types.gen';

export type ChatMode = 'mock' | 'live';

export interface Config {
  live_available: boolean;
  router_model: string;
  agent_model: string;
  /** The server's settings (KEEP_ALIVE_S, MAX_ACTIVE_THREADS_PER_CHAT, ...). */
  defaults: Record<string, unknown>;
}

export interface ScenarioInfo {
  name: string;
  description: string;
  people: string[];
  duration_s: number;
  live_ok: boolean;
  serial_baseline_median_s: number | null;
  concurrent_median_s: number | null;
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
    throw new Error(detail);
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
  postMessage: (chatId: string, sender: string, text: string, replyTo: number | null) =>
    request<{ seq: number; eid: number }>(
      'POST',
      `/api/chats/${encodeURIComponent(chatId)}/messages`,
      replyTo === null ? { sender, text } : { sender, text, reply_to: replyTo },
    ),
  runScenario: (name: string, body: { mode: ChatMode; speed?: number; serial?: boolean }) =>
    request<{ chat_id: string }>('POST', `/api/scenarios/${encodeURIComponent(name)}/run`, body),
  killAgent: (chatId: string, agentId: string) =>
    request<void>('POST', `/api/chats/${encodeURIComponent(chatId)}/agents/${encodeURIComponent(agentId)}/kill`),
};

export type SocketStatus = 'connecting' | 'open' | 'reconnecting' | 'closed';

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
      if (typeof ev?.eid !== 'number' || typeof ev.type !== 'string') return; // e.g. a ping frame
      if (ev.eid <= this.lastEid) return;
      this.lastEid = ev.eid;
      this.onEvent(ev);
    };
    ws.onclose = () => {
      if (this.ws !== ws || this.closed) return;
      this.ws = null;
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
