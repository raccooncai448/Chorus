// Lanes: a pure fold of the event stream into one timeline per main agent, and the
// selectors the view draws from. Nothing here touches the shared reducer or logic.ts.
import type { AgentInfo, ChorusEvent, Request } from '../../state/types.gen';

/** What an agent is doing during one stretch of its lane. */
export type SegKind = 'queued' | 'thinking' | 'tool' | 'writing' | 'delegate' | 'gate';
/** A point event drawn on a lane. */
export type MarkKind = 'posted' | 'stale' | 'cancelled' | 'stopped' | 'failed' | 'amended';

export interface Segment {
  kind: SegKind;
  /** Chat-clock seconds. `t1` is null while the segment is still open (the bar keeps growing). */
  t0: number;
  t1: number | null;
  request: string | null;
  tool: string | null;
}

export interface Marker {
  kind: MarkKind;
  t: number;
  request: string | null;
  /** Extra words for the tooltip (the tool that was stopped, the gate's verdict, ...). */
  note: string;
}

export interface Lane {
  /** The agent's id, e.g. "A1". */
  id: string;
  threadId: string;
  requester: string;
  /** When the agent was spawned. */
  t0: number;
  segments: Segment[];
  markers: Marker[];
  /** The requests this agent worked on, in order, without repeats. */
  requests: string[];
  /** The last tool segment that closed, so a `tool_finished` arriving after the phase change still finds it. */
  lastTool: { tool: string; t: number } | null;
  /** Tool calls made by this agent's sub-agents. */
  subCalls: number;
  ended: 'retired' | 'crashed' | null;
}

export interface ReqInfo {
  label: string;
  requester: string;
  text: string;
  threadId: string;
  /** When the request arrived: the `t` of the message that asked for it (else when it was created). */
  createdT: number;
}

export interface LanesState {
  chatId: string | null;
  lastEid: number;
  /** `t` of the first message: the origin of the time axis. */
  origin: number | null;
  /** `t` and `ts` of the latest event folded. */
  lastT: number;
  lastTs: string;
  lanes: Record<string, Lane>;
  requests: Record<string, ReqInfo>;
  /** Message seq -> its `t`, to date a request from the message that started it. */
  msgT: Record<number, number>;
  /** Request id -> the agent that last worked on it. */
  agentOf: Record<string, string>;
}

export const emptyLanes = (): LanesState => ({ chatId: null, lastEid: 0, origin: null, lastT: 0, lastTs: '', lanes: {}, requests: {}, msgT: {}, agentOf: {} });

const PHASE_KIND: Partial<Record<AgentInfo['phase'], SegKind>> = { queued: 'queued', thinking: 'thinking', tool: 'tool', submitting: 'gate' };

export function toolKind(tool: string | null): SegKind {
  if (tool === 'create_tool') return 'writing';
  if (tool === 'delegate') return 'delegate';
  return 'tool';
}

const isSub = (args: unknown): boolean => {
  const v = (args as { _sub?: unknown } | null | undefined)?._sub;
  return v !== undefined && v !== null && v !== false;
};

const openSeg = (lane: Lane): Segment | null => {
  const s = lane.segments[lane.segments.length - 1];
  return s && s.t1 === null ? s : null;
};

/** Close the lane's open segment at `t` (a segment of no length is dropped). Returns a new lane. */
function close(lane: Lane, t: number): Lane {
  const cur = openSeg(lane);
  if (!cur) return lane;
  const rest = lane.segments.slice(0, -1);
  const lastTool = cur.tool ? { tool: cur.tool, t } : lane.lastTool;
  if (t <= cur.t0) return { ...lane, segments: rest, lastTool };
  return { ...lane, segments: [...rest, { ...cur, t1: t }], lastTool };
}

/** Put the lane into `kind` from `t` on (null: nothing open). */
function enter(lane: Lane, kind: SegKind | null, t: number, request: string | null, tool: string | null): Lane {
  const cur = openSeg(lane);
  if (cur && kind === cur.kind && (tool ?? cur.tool) === cur.tool && (request ?? cur.request) === cur.request) return lane;
  // Same work, and only now we learn which request it is for: name it in place.
  if (cur && kind === cur.kind && tool === cur.tool && cur.request === null && request !== null) {
    const named = { ...lane, segments: [...lane.segments.slice(0, -1), { ...cur, request }] };
    return named.requests.includes(request) ? named : { ...named, requests: [...named.requests, request] };
  }
  let next = close(lane, t);
  if (kind === null) return next;
  const req = request ?? cur?.request ?? null;
  // Picking the same work up again right where it stopped: carry on in the same segment.
  const prev = next.segments[next.segments.length - 1];
  if (prev && prev.t1 === t && prev.kind === kind && prev.tool === tool && prev.request === req) {
    next = { ...next, segments: [...next.segments.slice(0, -1), { ...prev, t1: null }] };
  } else {
    next = { ...next, segments: [...next.segments, { kind, t0: t, t1: null, request: req, tool }] };
  }
  if (req && !next.requests.includes(req)) next = { ...next, requests: [...next.requests, req] };
  return next;
}

const mark = (lane: Lane, kind: MarkKind, t: number, request: string | null, note = ''): Lane => ({ ...lane, markers: [...lane.markers, { kind, t, request, note }] });

function reqInfo(r: Request, seenT: number): ReqInfo {
  const first = r.turns?.find((x) => x.kind === 'create') ?? r.turns?.[0];
  return { label: r.label, requester: r.requester, text: first?.text ?? '', threadId: r.thread_id, createdT: Math.min(seenT, typeof r.created_t === 'number' ? r.created_t : seenT) };
}

/** Fold one event. Events of another chat, or an eid that goes backwards, start a fresh fold. */
export function foldLanes(prev: LanesState, ev: ChorusEvent): LanesState {
  let s = prev;
  if (ev.chat_id !== s.chatId || ev.eid <= s.lastEid) s = { ...emptyLanes(), chatId: ev.chat_id };
  s = { ...s, lastEid: ev.eid, lastT: Math.max(s.lastT, ev.t), lastTs: ev.ts };
  const t = ev.t;

  const lane = (id: string, threadId = ''): Lane =>
    s.lanes[id] ?? { id, threadId, requester: s.requests[threadId]?.requester ?? '', t0: t, segments: [], markers: [], requests: [], lastTool: null, subCalls: 0, ended: null };
  const put = (l: Lane) => {
    if (s.lanes[l.id] !== l) s = { ...s, lanes: { ...s.lanes, [l.id]: l } };
  };
  const seeRequest = (r: Request) => {
    s = { ...s, requests: { ...s.requests, [r.id]: reqInfo(r, s.requests[r.id]?.createdT ?? s.msgT[r.origin_seq] ?? t) } };
  };
  /** The lane working on a request: its agent, else the newest lane of its thread. */
  const laneOf = (rid: string): Lane | null => {
    const a = s.agentOf[rid];
    if (a && s.lanes[a]) return s.lanes[a];
    const th = s.requests[rid]?.threadId;
    const inThread = Object.values(s.lanes).filter((l) => th !== undefined && l.threadId === th);
    return inThread.length ? inThread.reduce((x, y) => (y.t0 >= x.t0 ? y : x)) : null;
  };
  /**
   * A new agent's lane starts when the message it was spawned for arrived, not when the
   * agent itself appeared: the time in between (routing, waiting for a slot) is drawn as waiting.
   */
  const spawn = (a: AgentInfo) => {
    if (s.lanes[a.id]) return;
    const waiting = Object.entries(s.requests)
      .filter(([rid, r]) => r.threadId === a.thread_id && s.agentOf[rid] === undefined && r.createdT < t)
      .sort((x, y) => x[1].createdT - y[1].createdT)[0];
    if (!waiting) return;
    const [rid, r] = waiting;
    const l = lane(a.id, a.thread_id);
    put({ ...l, t0: r.createdT, segments: [{ kind: 'queued', t0: r.createdT, t1: null, request: rid, tool: null }], requests: [rid] });
  };
  const applyAgent = (a: AgentInfo) => {
    let l = lane(a.id, a.thread_id);
    if (!l.threadId) l = { ...l, threadId: a.thread_id };
    if (!l.requester && s.requests[a.thread_id]) l = { ...l, requester: s.requests[a.thread_id].requester };
    if (a.current_request) s = { ...s, agentOf: { ...s.agentOf, [a.current_request]: a.id } };
    const kind = a.phase === 'tool' ? toolKind(a.current_tool) : (PHASE_KIND[a.phase] ?? null);
    l = enter(l, kind, t, a.current_request, a.phase === 'tool' ? a.current_tool : null);
    if (a.phase === 'retired' || a.phase === 'crashed') l = { ...l, ended: a.phase };
    else if (l.ended) l = { ...l, ended: null };
    put(l);
  };

  switch (ev.type) {
    case 'message_logged':
      if (s.origin === null) s = { ...s, origin: t };
      if (!ev.payload.message.is_agent) s = { ...s, msgT: { ...s.msgT, [ev.payload.message.seq]: t } };
      break;
    case 'request_created':
    case 'request_restarted':
      seeRequest(ev.payload.request);
      break;
    case 'request_started': {
      const r = ev.payload.request;
      seeRequest(r);
      s = { ...s, agentOf: { ...s.agentOf, [r.id]: ev.payload.agent_id } };
      let l = lane(ev.payload.agent_id, r.thread_id);
      if (!l.requester) l = { ...l, requester: s.requests[r.thread_id]?.requester ?? r.requester };
      // The agent is about to pick this up; the phase events that follow say how.
      if (!openSeg(l)) l = enter(l, 'queued', t, r.id, null);
      else if (!l.requests.includes(r.id)) l = { ...l, requests: [...l.requests, r.id] };
      put(l);
      break;
    }
    case 'request_amended': {
      const r = ev.payload.request;
      seeRequest(r);
      const l = laneOf(r.id);
      if (l && ev.payload.cause === 'message') put(mark(l, 'amended', t, r.id, `by ${ev.payload.by}`));
      break;
    }
    case 'request_cancelled': {
      const r = ev.payload.request;
      seeRequest(r);
      const l = laneOf(r.id);
      if (l) put(mark(l, 'cancelled', t, r.id, `by ${ev.payload.by}`));
      break;
    }
    case 'request_failed': {
      const r = ev.payload.request;
      seeRequest(r);
      const l = laneOf(r.id);
      if (l) put(mark(l, 'failed', t, r.id, ev.payload.reason));
      break;
    }
    case 'agent_spawned':
      spawn(ev.payload.agent);
      applyAgent(ev.payload.agent);
      break;
    case 'agent_phase':
    case 'agent_folded':
    case 'agent_retired':
    case 'agent_crashed':
      applyAgent(ev.payload.agent);
      break;
    case 'tool_started': {
      const p = ev.payload;
      let l = lane(p.agent_id);
      if (isSub(p.args)) l = { ...l, subCalls: l.subCalls + 1 };
      else l = enter(l, toolKind(p.tool), t, p.request_id, p.tool);
      put(l);
      break;
    }
    case 'tool_finished': {
      const p = ev.payload;
      const l = s.lanes[p.agent_id];
      if (!l || p.ok) break;
      // Only the worker's own call counts: a sub-agent's tool does not match the lane's tool segment.
      const cur = openSeg(l);
      const own = (cur !== null && cur.tool === p.tool) || (l.lastTool !== null && l.lastTool.tool === p.tool && t - l.lastTool.t <= 0.25);
      if (own) put(mark(l, 'stopped', t, p.request_id, p.tool));
      break;
    }
    case 'gate_verdict': {
      const p = ev.payload;
      if (p.verdict === 'ok') break;
      const l = laneOf(p.request_id);
      if (l) put(mark(l, 'stale', t, p.request_id, p.verdict));
      break;
    }
    case 'reply_posted': {
      const p = ev.payload;
      seeRequest(p.request);
      const l = laneOf(p.request.id);
      // A cancel or failure already has its own marker.
      if (l && (p.kind === 'answer' || p.kind === 'correction')) put(mark(l, 'posted', t, p.request.id, p.kind));
      break;
    }
    case 'run_finished':
      for (const l of Object.values(s.lanes)) put(close(l, t));
      break;
    default:
      break;
  }
  return s;
}

export const foldAllLanes = (events: ChorusEvent[], from: LanesState = emptyLanes()): LanesState => events.reduce(foldLanes, from);

// ---- selectors ----

export const isActive = (lane: Lane): boolean => openSeg(lane) !== null;
export const currentSegment = openSeg;
export const anyActive = (s: LanesState): boolean => Object.values(s.lanes).some(isActive);

const agentNo = (id: string) => {
  const n = Number(id.replace(/\D+/g, ''));
  return Number.isFinite(n) ? n : 0;
};

/** Lanes in the order they started (ties: by agent number). */
export function orderedLanes(s: LanesState): Lane[] {
  return Object.values(s.lanes).sort((a, b) => a.t0 - b.t0 || agentNo(a.id) - agentNo(b.id) || a.id.localeCompare(b.id));
}

/** The time axis starts at the first message (or the first agent, if no message was seen). */
export function originOf(s: LanesState): number {
  if (s.origin !== null) return s.origin;
  const starts = Object.values(s.lanes).map((l) => l.t0);
  return starts.length ? Math.min(...starts) : 0;
}

/** Where a lane's drawing ends, in chat time, with open segments running up to `now`. */
export function laneEnd(lane: Lane, now: number): number {
  let end = lane.t0;
  for (const g of lane.segments) end = Math.max(end, g.t1 ?? Math.max(now, g.t0));
  for (const m of lane.markers) end = Math.max(end, m.t);
  return end;
}

/** Seconds from the origin to the end of everything drawn. */
export function extentOf(s: LanesState, now: number): number {
  const o = originOf(s);
  let end = o;
  for (const l of Object.values(s.lanes)) end = Math.max(end, laneEnd(l, now));
  return Math.max(0, end - o);
}

export function fmtSecs(sec: number): string {
  const v = Math.max(0, sec);
  if (v < 60) return `${v.toFixed(1)} s`;
  return `${Math.floor(v / 60)}m ${String(Math.floor(v % 60)).padStart(2, '0')}s`;
}

export interface LanesCounts {
  agents: number;
  working: number;
  done: number;
  posted: number;
}
export function countsOf(s: LanesState): LanesCounts {
  const all = Object.values(s.lanes);
  const working = all.filter(isActive).length;
  return { agents: all.length, working, done: all.length - working, posted: all.reduce((n, l) => n + l.markers.filter((m) => m.kind === 'posted').length, 0) };
}

/** "50 agents · 37 working · 13 done · 12.4 s" */
export function lanesSummary(s: LanesState, now: number): string {
  const c = countsOf(s);
  if (c.agents === 0) return 'No agents yet';
  return [`${c.agents} agent${c.agents === 1 ? '' : 's'}`, `${c.working} working`, `${c.done} done`, fmtSecs(extentOf(s, now))].join(' · ');
}

const STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600];
/** A few round tick values (seconds) for an axis that runs from 0 to `max`. */
export function axisTicks(max: number, want = 6): number[] {
  const step = STEPS.find((x) => max / x <= want) ?? STEPS[STEPS.length - 1];
  const out: number[] = [];
  for (let v = 0; v <= max + 1e-9; v += step) out.push(v);
  return out;
}
export const fmtTick = (sec: number, max: number): string => (max < 120 ? `${sec}s` : `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, '0')}`);

export const SEG_LABEL: Record<SegKind, string> = {
  queued: 'Waiting to start',
  thinking: 'Thinking',
  tool: 'Running a tool',
  writing: 'Writing a tool',
  delegate: 'Sub-agents working',
  gate: 'At the gate',
};
export const MARK_LABEL: Record<MarkKind, string> = {
  posted: 'Answer posted',
  stale: 'Stale draft refused',
  cancelled: 'Cancelled',
  stopped: 'Tool stopped',
  failed: 'Failed',
  amended: 'Request changed',
};

/** One phrase for a segment: "Running wait_timer", "Thinking", ... */
export function segPhrase(g: Segment): string {
  if (g.kind === 'tool' && g.tool) return `Running ${g.tool}`;
  return SEG_LABEL[g.kind];
}

/** The segment covering chat time `t` on a lane, if any. */
export function segmentAt(lane: Lane, t: number, now: number): Segment | null {
  return lane.segments.find((g) => t >= g.t0 && t <= (g.t1 ?? Math.max(now, g.t0))) ?? null;
}

/** Seconds a lane spent per kind, in a fixed order, skipping kinds it never entered. */
export function timeByKind(lane: Lane, now: number): { kind: SegKind; secs: number }[] {
  const sum: Partial<Record<SegKind, number>> = {};
  for (const g of lane.segments) sum[g.kind] = (sum[g.kind] ?? 0) + Math.max(0, (g.t1 ?? Math.max(now, g.t0)) - g.t0);
  return (Object.keys(SEG_LABEL) as SegKind[]).filter((k) => sum[k] !== undefined).map((k) => ({ kind: k, secs: sum[k]! }));
}

/** The request a click on the lane opens: what it is working on, else the last thing it worked on. */
export function laneRequest(lane: Lane): string | null {
  return openSeg(lane)?.request ?? lane.requests[lane.requests.length - 1] ?? null;
}
