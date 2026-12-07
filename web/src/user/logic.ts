// Pure logic for the user view (`/chat`): who gets a row header, what counts as
// "for you", what is still unread, and what the tab title says.
import { ASSISTANT_NAME, mentionsName, USER_NAME } from '../components/Mentions';
import type { ChatThreads, UIState } from '../state/reducer';
import type { ChorusEvent, Message, Request } from '../state/types.gen';

export const ME = USER_NAME;

/** Consecutive messages from one sender collapse under one header within this gap. */
export const GROUP_GAP_MS = 5 * 60 * 1000;

export interface MainRow {
  seq: number;
  /** True when the row shows avatar, name and time; false when it tucks under the row above. */
  head: boolean;
}

/**
 * Decide which main-chat rows start a new group. A row collapses under the one
 * above when the sender is the same, the two are close in time, the row above
 * has no reply thread hanging off it (a reply bar ends a group), and neither is
 * a thread reply that was also sent to the channel (those carry their own line).
 */
export function groupRows(st: UIState, threads: ChatThreads, timeOf: (seq: number) => number, gapMs = GROUP_GAP_MS): MainRow[] {
  const out: MainRow[] = [];
  let prev: Message | null = null;
  for (const seq of threads.main) {
    const m = st.messages[seq];
    const joins =
      prev !== null &&
      prev.sender === m.sender &&
      prev.is_agent === m.is_agent &&
      !threads.replies[prev.seq] &&
      threads.rootOf[seq] === undefined &&
      threads.rootOf[prev.seq] === undefined &&
      timeOf(seq) - timeOf(prev.seq) <= gapMs;
    out.push({ seq, head: !joins });
    prev = m;
  }
  return out;
}

/** The same grouping for the replies of one thread, as the thread pane lists them. */
export function groupThread(st: UIState, replies: number[], timeOf: (seq: number) => number, gapMs = GROUP_GAP_MS): MainRow[] {
  const out: MainRow[] = [];
  let prev: Message | null = null;
  for (const seq of replies) {
    const m = st.messages[seq];
    const joins = prev !== null && prev.sender === m.sender && prev.is_agent === m.is_agent && !m.is_agent && timeOf(seq) - timeOf(prev.seq) <= gapMs;
    out.push({ seq, head: !joins });
    prev = m;
  }
  return out;
}

export interface Attention {
  seq: number;
  /** `mention`: someone wrote @User. `reply`: Chorus answered a request User made, or someone replied in User's thread. */
  kind: 'mention' | 'reply';
  /** The root message whose thread holds this message, or null for a top-level message. */
  host: number | null;
}

/** Every message that deserves User's attention, in seq order. */
export function attention(st: UIState, threads: ChatThreads): Attention[] {
  const out: Attention[] = [];
  for (const seq of st.seqs) {
    const m = st.messages[seq];
    const host = threads.rootOf[seq] ?? null;
    if (!m.is_agent && m.sender === ME) continue;
    if (mentionsName(m.text, ME)) {
      out.push({ seq, kind: 'mention', host });
      continue;
    }
    if (m.reply_kind === 'cancel_ack') continue;
    const root = host !== null ? st.messages[host] : undefined;
    const myThread = !!root && !root.is_agent && root.sender === ME;
    if (!m.is_agent) {
      // A person's reply in a thread User started.
      if (myThread) out.push({ seq, kind: 'reply', host });
      continue;
    }
    const requester = m.request_id ? st.requests[m.request_id]?.requester : undefined;
    if (requester === ME || (requester === undefined && myThread)) out.push({ seq, kind: 'reply', host });
  }
  return out;
}

export const unreadOf = (items: Attention[], read: Record<number, true>) => items.filter((a) => !read[a.seq]);

/** Thread root seq -> how many unread items sit in its thread. */
export function threadUnread(unread: Attention[]): Record<number, number> {
  const out: Record<number, number> = {};
  for (const a of unread) if (a.host !== null) out[a.host] = (out[a.host] ?? 0) + 1;
  return out;
}

/** The tab title: the unread count shows only while the tab is hidden. */
export const titleFor = (unread: number, hidden: boolean) => (hidden && unread > 0 ? `(${unread}) Chorus` : 'Chorus');

/** Wall-clock time of day, e.g. "10:42 AM". */
export function clock(ms: number): string {
  if (!Number.isFinite(ms)) return '';
  return new Date(ms).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
}

export const firstLine = (text: string, max = 90) => {
  const line = text.trim().split('\n')[0] ?? '';
  return line.length > max ? line.slice(0, max - 1).trimEnd() + '…' : line;
};

/** What the toast for an attention item says. */
export function toastText(m: Message, kind: Attention['kind']): { title: string; body: string } {
  const who = m.is_agent ? ASSISTANT_NAME : m.sender;
  return { title: kind === 'mention' ? `${who} mentioned you` : `${who} replied to you`, body: firstLine(m.text) };
}

/** Up to `max` distinct people who replied in a thread, in the order they first did; Chorus counts as one. */
export function participants(st: UIState, replies: number[], max = 3): { name: string; isAgent: boolean }[] {
  const out: { name: string; isAgent: boolean }[] = [];
  for (const seq of replies) {
    const m = st.messages[seq];
    if (!m) continue;
    const who = { name: m.is_agent ? ASSISTANT_NAME : m.sender, isAgent: m.is_agent };
    if (!out.some((p) => p.name === who.name && p.isAgent === who.isAgent)) out.push(who);
    if (out.length === max) break;
  }
  return out;
}

/** People who posted in the chat and are not in `known` (the senders of a scripted trace), in order of appearance. */
export function otherSenders(st: Pick<UIState, 'seqs' | 'messages'>, known: readonly string[]): string[] {
  const seen = new Set(known);
  const out: string[] = [];
  for (const seq of st.seqs) {
    const m = st.messages[seq];
    if (m.is_agent || seen.has(m.sender)) continue;
    seen.add(m.sender);
    out.push(m.sender);
  }
  return out;
}

/** The trace banner's status line. `waiting`: requests are still in flight. */
export function traceStatus(demo: { status: string; step: number; steps: number } | null, waiting: boolean, runFinished = false): string {
  if (!demo) return waiting ? 'Playing · waiting for Chorus' : runFinished ? 'Finished' : 'Playing';
  const n = demo.steps;
  const all = `All ${n} ${n === 1 ? 'message' : 'messages'} sent`;
  if (demo.status !== 'finished' && demo.step < n) return `Playing · ${demo.step} of ${n} ${n === 1 ? 'message' : 'messages'} sent`;
  if (waiting || demo.status !== 'finished') return `${all} · waiting for Chorus`;
  return 'Finished';
}

export const replyCount = (n: number) => (n === 1 ? '1 reply' : `${n} replies`);

/**
 * Slack's typing line: "Alice is typing…", "Alice and Bob are typing…",
 * "Alice, Bob and Chorus are typing…"; four or more are "Several people are typing…".
 */
export function typingLine(names: string[]): string {
  if (names.length === 0) return '';
  if (names.length === 1) return `${names[0]} is typing…`;
  if (names.length === 2) return `${names[0]} and ${names[1]} are typing…`;
  if (names.length === 3) return `${names[0]}, ${names[1]} and ${names[2]} are typing…`;
  return 'Several people are typing…';
}

/** Who the typing line names: co-workers in the order they started, the assistant last. */
export function typists(typing: Record<string, number>, assistantWorking: boolean): string[] {
  const names = Object.keys(typing).filter((n) => n !== ASSISTANT_NAME);
  return assistantWorking ? [...names, ASSISTANT_NAME] : names;
}

// ---- the Activity panel: what Chorus is doing, one row per request ----

/** A tool call that has started and not finished. */
export interface ToolCall {
  eid: number;
  tool: string;
  args: Record<string, unknown>;
  /** The sub-agent that made the call (`args._sub`), or null for the worker itself. */
  sub: number | null;
}

/** What the request rows need beyond the folded board: calls in flight and wall-clock marks. */
export interface RequestWork {
  calls: ToolCall[];
  /** True from creation (or a re-opening amendment) until the request settles or ends. */
  open: boolean;
  /** Wall-clock ms the request was created or last re-opened. */
  openedAt: number;
  /** Wall-clock ms a worker picked it up since then, or null while it waits. */
  startedAt: number | null;
  /** Wall-clock ms of the reply that settled it, or null. */
  answeredAt: number | null;
}
export type Work = Record<string, RequestWork>;

const subOf = (args: unknown): number | null => {
  const v = (args as { _sub?: unknown } | null | undefined)?._sub;
  return typeof v === 'number' ? v : null;
};

/**
 * Fold one event into the per-request work state. Pure; returns the same object
 * when the event changes nothing. `tool_finished` carries no call id, so it ends
 * the oldest call of that tool for the request (of that sub-agent, when it says).
 */
export function foldWork(w: Work, ev: ChorusEvent): Work {
  const at = Date.parse(ev.ts);
  const put = (rid: string, patch: Partial<RequestWork>): Work => ({
    ...w,
    [rid]: { ...(w[rid] ?? { calls: [], open: true, openedAt: at, startedAt: null, answeredAt: null }), ...patch },
  });
  switch (ev.type) {
    case 'request_created':
      return put(ev.payload.request.id, { calls: [], open: true, openedAt: at, startedAt: null, answeredAt: null });
    case 'request_amended': {
      const r = ev.payload.request;
      if (w[r.id]?.open || r.status !== 'active' || r.settled) return w;
      return put(r.id, { open: true, openedAt: at, startedAt: null, answeredAt: null });
    }
    case 'request_started': {
      const rid = ev.payload.request.id;
      return w[rid]?.startedAt != null ? w : put(rid, { startedAt: at });
    }
    case 'request_restarted':
      return put(ev.payload.request.id, { calls: [], startedAt: null });
    case 'request_cancelled':
    case 'request_failed':
      return put(ev.payload.request.id, { calls: [], open: false });
    case 'tool_started': {
      const p = ev.payload;
      return put(p.request_id, { calls: [...(w[p.request_id]?.calls ?? []), { eid: ev.eid, tool: p.tool, args: p.args ?? {}, sub: subOf(p.args) }] });
    }
    case 'tool_finished': {
      const p = ev.payload as typeof ev.payload & { args?: unknown; sub?: unknown };
      const calls = w[p.request_id]?.calls ?? [];
      const sub = typeof p.sub === 'number' ? p.sub : subOf(p.args);
      let i = calls.findIndex((c) => c.tool === p.tool && c.sub === sub);
      if (i < 0) i = calls.findIndex((c) => c.tool === p.tool);
      if (i < 0) return w;
      let left = calls.filter((_, k) => k !== i);
      // Sub-agents live inside a delegate call: once none is running, nothing of theirs is either.
      if (!left.some((c) => c.tool === 'delegate' && c.sub === null)) left = left.filter((c) => c.sub === null);
      return put(p.request_id, { calls: left });
    }
    case 'reply_posted': {
      const { request: r, kind } = ev.payload;
      if (kind === 'answer' || kind === 'correction') return r.settled ? put(r.id, { calls: [], open: false, answeredAt: at }) : w;
      return put(r.id, { calls: [], open: false });
    }
    default:
      return w;
  }
}

export type RequestStatus = 'queued' | 'working' | 'updating' | 'answered' | 'cancelled' | 'failed';
export const STATUS_LABEL: Record<RequestStatus, string> = {
  queued: 'Queued',
  working: 'Working',
  updating: 'Updating',
  answered: 'Answered',
  cancelled: 'Cancelled',
  failed: 'Failed',
};

/** The one word the panel shows for a request. "Updating": amended after an answer was already posted. */
export function requestStatus(r: Request): RequestStatus {
  if (r.status === 'cancelled') return 'cancelled';
  if (r.status === 'failed') return 'failed';
  if (r.settled) return 'answered';
  if (r.emitted !== null && r.emitted !== undefined) return 'updating';
  return r.phase === 'queued' ? 'queued' : 'working';
}

export const isInFlight = (s: RequestStatus) => s === 'queued' || s === 'working' || s === 'updating';

export const BUILTIN_TOOLS: readonly string[] = ['submit_answer', 'board_search', 'board_get', 'delegate', 'create_tool', 'list_tools'];
/** Anything that is not built in was written by a worker into the chat's shared toolbox. */
export const isToolboxTool = (tool: string) => !BUILTIN_TOOLS.includes(tool);

const str = (v: unknown) => (typeof v === 'string' ? v : '');

/** Up to two short scalar argument values, e.g. "NVDA, 30d". */
function shortArgs(args: Record<string, unknown>): string {
  const out: string[] = [];
  for (const [k, v] of Object.entries(args)) {
    if (k.startsWith('_')) continue;
    const text = typeof v === 'string' ? v.trim() : typeof v === 'number' || typeof v === 'boolean' ? String(v) : '';
    if (!text || text.length > 24) continue;
    out.push(text);
    if (out.length === 2) break;
  }
  return out.join(', ');
}

/**
 * A tool call in plain words: "Writing a tool · price_history", "Reading the board · R1",
 * and for a toolbox tool "Using price_history · NVDA, 30d".
 */
export function toolPhrase(tool: string, args: Record<string, unknown> = {}, label?: (rid: string) => string | undefined): string {
  const withArg = (verb: string, arg: string) => (arg ? `${verb} · ${firstLine(arg, 36)}` : verb);
  switch (tool) {
    case 'create_tool':
      return withArg('Writing a tool', str(args.name));
    case 'list_tools':
      return 'Checking the toolbox';
    case 'board_search':
      return withArg('Searching the board', str(args.query) || str(args.q) || shortArgs(args));
    case 'board_get': {
      const id = str(args.request_id) || str(args.label) || str(args.request) || str(args.id) || shortArgs(args);
      return withArg('Reading the board', label?.(id) ?? id);
    }
    case 'delegate':
      return withArg('Delegating', str(args.task));
    case 'noop': // the mock worker's stand-in for real work
      return 'Working…';
    case 'submit_answer':
      return 'Checking before posting…';
    default:
      return withArg(`Using ${tool}`, shortArgs(args));
  }
}

// ---- the toolbox: tools the workers wrote for this chat ----

export interface ToolboxTool {
  name: string;
  description: string;
  /** JSON Schema of the arguments. */
  parameters: unknown;
  /** Python source. */
  code: string;
  /** The request whose worker wrote this version. */
  by: string;
  /** 1 when first written, +1 each time the name is written again. */
  version: number;
  /** eid of the event that created this version: newest first in the list. */
  createdEid: number;
  /** Wall-clock ms it was last created or used, for the brief highlight. */
  touchedAt: number;
}

export interface Toolbox {
  tools: Record<string, ToolboxTool>;
  /** `tool_started` count per toolbox tool name, sub-agent calls included. */
  uses: Record<string, number>;
  /** Tool name -> the requests that used it. */
  users: Record<string, string[]>;
  /** Request id -> the tool names it wrote. */
  wrote: Record<string, string[]>;
  /** `create_tool` calls that have started and not finished, oldest first. */
  pending: { agent: string; request: string; args: Record<string, unknown> }[];
}

export const emptyToolbox = (): Toolbox => ({ tools: {}, uses: {}, users: {}, wrote: {}, pending: [] });

/**
 * Fold one event into the toolbox. A tool exists once its `create_tool` call finishes
 * with ok=true; the finish is matched to the oldest unfinished start of the same agent
 * and request. Pure; returns the same object when nothing changes.
 */
export function foldToolbox(tb: Toolbox, ev: ChorusEvent): Toolbox {
  const at = Date.parse(ev.ts);
  if (ev.type === 'tool_started') {
    const p = ev.payload;
    if (p.tool === 'create_tool') return { ...tb, pending: [...tb.pending, { agent: p.agent_id, request: p.request_id, args: p.args ?? {} }] };
    if (!isToolboxTool(p.tool)) return tb;
    const users = tb.users[p.tool] ?? [];
    const tool = tb.tools[p.tool];
    return {
      ...tb,
      uses: { ...tb.uses, [p.tool]: (tb.uses[p.tool] ?? 0) + 1 },
      users: users.includes(p.request_id) ? tb.users : { ...tb.users, [p.tool]: [...users, p.request_id] },
      tools: tool ? { ...tb.tools, [p.tool]: { ...tool, touchedAt: at } } : tb.tools,
    };
  }
  if (ev.type === 'tool_finished' && ev.payload.tool === 'create_tool') {
    const p = ev.payload;
    const i = tb.pending.findIndex((c) => c.agent === p.agent_id && c.request === p.request_id);
    if (i < 0) return tb;
    const { args } = tb.pending[i];
    const pending = tb.pending.filter((_, k) => k !== i);
    const name = str(args.name);
    if (!p.ok || !name) return { ...tb, pending };
    const wrote = tb.wrote[p.request_id] ?? [];
    return {
      ...tb,
      pending,
      tools: {
        ...tb.tools,
        [name]: {
          name,
          description: str(args.description),
          parameters: args.parameters ?? null,
          code: str(args.code),
          by: p.request_id,
          version: (tb.tools[name]?.version ?? 0) + 1,
          createdEid: ev.eid,
          touchedAt: at,
        },
      },
      wrote: wrote.includes(name) ? tb.wrote : { ...tb.wrote, [p.request_id]: [...wrote, name] },
    };
  }
  return tb;
}

export interface ToolRow extends ToolboxTool {
  /** Label of the request that wrote it, e.g. "R2". */
  byLabel: string;
  uses: number;
  /** The arguments, compactly: "symbol: string, days?: integer". */
  params: string;
}

/** A JSON Schema's properties on one line; optional ones carry a "?". */
export function paramsLine(schema: unknown): string {
  const s = schema as { properties?: Record<string, { type?: unknown }>; required?: unknown } | null;
  if (!s || typeof s !== 'object' || !s.properties || typeof s.properties !== 'object') return '';
  const required = Array.isArray(s.required) ? s.required : [];
  return Object.entries(s.properties)
    .map(([k, v]) => `${k}${required.includes(k) ? '' : '?'}: ${typeof v?.type === 'string' ? v.type : Array.isArray(v?.type) ? v.type.join(' | ') : 'any'}`)
    .join(', ');
}

/** The toolbox as the panel lists it, newest first. */
export function toolRows(st: UIState, tb: Toolbox): ToolRow[] {
  return Object.values(tb.tools)
    .sort((a, b) => b.createdEid - a.createdEid)
    .map((t) => ({ ...t, byLabel: st.requests[t.by]?.label ?? t.by, uses: tb.uses[t.name] ?? 0, params: paramsLine(t.parameters) }));
}

export interface NowLine {
  text: string;
  /** Calls sub-agents have in flight, shown nested under the line. */
  subs: { key: number; text: string }[];
}

/** What the worker on an in-flight request is doing right now, from its calls in flight and its phase. */
export function nowLine(st: UIState, work: Work, rid: string): NowLine | null {
  const r = st.requests[rid];
  if (!r) return null;
  const status = requestStatus(r);
  if (!isInFlight(status)) return null;
  const label = (id: string) => st.requests[id]?.label;
  const calls = work[rid]?.calls ?? [];
  const delegates = calls.filter((c) => c.tool === 'delegate' && c.sub === null).length;
  if (delegates > 0) {
    return {
      text: `${delegates} sub-agent${delegates === 1 ? '' : 's'} working`,
      subs: calls.filter((c) => c.sub !== null).map((c) => ({ key: c.eid, text: `sub-agent ${c.sub} · ${toolPhrase(c.tool, c.args, label)}` })),
    };
  }
  const own = calls.filter((c) => c.sub === null);
  if (own.length) {
    const c = own[own.length - 1];
    return { text: toolPhrase(c.tool, c.args, label), subs: [] };
  }
  const agent = st.agentIds.map((id) => st.agents[id]).find((a) => a.live && a.current_request === rid);
  if (agent?.phase === 'submitting') return { text: 'Checking before posting…', subs: [] };
  if (status === 'queued') return null;
  return { text: 'Thinking…', subs: [] };
}

export interface Badge {
  /** Unique within a request; `wrote:<tool>` and `reused:<tool>` for toolbox badges. */
  key: string;
  text: string;
  tip?: string;
}

export const STALE_TIP = 'A draft answer was out of date by the time it was ready, so it was discarded and redone';

/** Things that happened to a request and are worth a small badge. */
export function badgesOf(st: UIState, rid: string, tb?: Toolbox): Badge[] {
  const r = st.requests[rid];
  if (!r) return [];
  const out: Badge[] = [];
  const marks = st.tracks[rid]?.marks ?? [];
  const amends = r.turns.filter((t) => t.kind === 'amend').length;
  if (amends > 0) out.push({ key: 'amended', text: amends > 1 ? `amended ×${amends}` : 'amended' });
  if (r.depends_on) out.push({ key: 'followup', text: `follow-up of ${st.requests[r.depends_on]?.label ?? r.depends_on}` });
  if (marks.some((m) => m.kind === 'stale')) out.push({ key: 'stale', text: 'stale draft discarded', tip: STALE_TIP });
  if (marks.some((m) => m.kind === 'correction')) out.push({ key: 'correction', text: 'correction sent' });
  if (r.restarts > 0) out.push({ key: 'restarted', text: 'restarted' });
  if (tb) {
    for (const name of tb.wrote[rid] ?? []) out.push({ key: `wrote:${name}`, text: `wrote ${name}` });
    // Reuse is the point of the toolbox: a tool some other request's worker wrote.
    for (const t of Object.values(tb.tools)) {
      if (t.by !== rid && !(tb.wrote[rid] ?? []).includes(t.name) && (tb.users[t.name] ?? []).includes(rid)) out.push({ key: `reused:${t.name}`, text: `reused ${t.name}` });
    }
  }
  return out;
}

export interface ActivityRow {
  id: string;
  label: string;
  requester: string;
  title: string;
  status: RequestStatus;
  now: NowLine | null;
  /** The worker that last picked the request up, e.g. "A2". */
  agent: string | null;
  /** Wall-clock ms the current stretch of work began (in flight only). */
  since: number | null;
  /** How long the last stretch took, from asking to the settling reply (answered only). */
  answeredMs: number | null;
  badges: Badge[];
  /** The message that created the request. */
  origin: number;
}

/** The board as the panel lists it: in-flight requests on top, newest first within each group. */
export function activityRows(st: UIState, work: Work, tb?: Toolbox): ActivityRow[] {
  const rows = st.requestIds.map((id): ActivityRow => {
    const r = st.requests[id];
    const status = requestStatus(r);
    const w = work[id];
    const live = isInFlight(status);
    return {
      id,
      label: r.label,
      requester: r.requester,
      title: firstLine(r.turns.find((t) => t.kind === 'create')?.text ?? st.messages[r.origin_seq]?.text ?? '', 140),
      status,
      now: nowLine(st, work, id),
      agent: st.requestAgent[id] ?? null,
      since: live && w ? (w.startedAt ?? w.openedAt) : null,
      answeredMs: status === 'answered' && w?.answeredAt != null ? Math.max(0, w.answeredAt - w.openedAt) : null,
      badges: badgesOf(st, id, tb),
      origin: r.origin_seq,
    };
  });
  rows.reverse();
  return [...rows.filter((r) => isInFlight(r.status)), ...rows.filter((r) => !isInFlight(r.status))];
}

export type AgentState = 'working' | 'idle' | 'retired' | 'starting';
export const AGENT_STATE_LABEL: Record<AgentState, string> = { working: 'Working', idle: 'Idle', retired: 'Retired', starting: 'Starting' };

/** One card per thread: the main agent that owns it and where its requests stand. */
export interface AgentCard {
  threadId: string;
  /** The agent that owns the thread now (or owned it last), e.g. "A2". */
  agent: string | null;
  state: AgentState;
  /** Who started the thread, and what it opened with. */
  owner: string;
  topic: string;
  /** The request whose message opened the thread (for opening it). */
  rootId: string;
  /** The request being answered right now. */
  current: ActivityRow | null;
  /** Requests in this thread waiting their turn, oldest first. */
  queue: ActivityRow[];
  answered: number;
  /** Cancelled or failed. */
  closed: number;
  wrote: string[];
  reused: string[];
}

const toolBadge = (b: Badge) => b.key.startsWith('wrote:') || b.key.startsWith('reused:');

export function agentCards(st: UIState, work: Work, tb?: Toolbox): AgentCard[] {
  const rows = new Map(activityRows(st, work, tb).map((r) => [r.id, r]));
  const threads: string[] = [];
  const byThread: Record<string, ActivityRow[]> = {};
  for (const id of st.requestIds) {
    const t = st.requests[id].thread_id;
    if (!byThread[t]) {
      byThread[t] = [];
      threads.push(t);
    }
    byThread[t].push(rows.get(id) as ActivityRow);
  }
  const cards = threads.map((threadId): AgentCard => {
    const mine = byThread[threadId];
    const agents = st.agentIds.map((id) => st.agents[id]).filter((a) => a.thread_id === threadId);
    const agent = agents.find((a) => a.live) ?? agents[agents.length - 1] ?? null;
    const flying = mine.filter((r) => isInFlight(r.status));
    const current = flying.find((r) => agent?.live && agent.current_request === r.id) ?? flying.find((r) => r.status !== 'queued') ?? null;
    const queue = flying.filter((r) => r !== current);
    const state: AgentState = !agent ? 'starting' : !agent.live ? (flying.length ? 'starting' : 'retired') : current ? 'working' : 'idle';
    const names = (prefix: string) => [...new Set(mine.flatMap((r) => r.badges.filter((b) => b.key.startsWith(prefix)).map((b) => b.key.slice(prefix.length))))];
    const wrote = names('wrote:');
    return {
      threadId,
      agent: agent?.id ?? null,
      state,
      owner: mine[0].requester,
      topic: mine[0].title,
      rootId: mine[0].id,
      current: current && { ...current, badges: current.badges.filter((b) => !toolBadge(b)) },
      queue,
      answered: mine.filter((r) => r.status === 'answered').length,
      closed: mine.filter((r) => r.status === 'cancelled' || r.status === 'failed').length,
      wrote,
      reused: names('reused:').filter((n) => !wrote.includes(n)),
    };
  });
  cards.reverse();
  const busy = (c: AgentCard) => c.current !== null || c.queue.length > 0;
  return [...cards.filter(busy), ...cards.filter((c) => !busy(c))];
}

/** "2 agents working · 1 idle · 3 tools". */
export function agentSummary(cards: AgentCard[], tb?: Toolbox): string {
  const working = cards.filter((c) => c.state === 'working' || c.state === 'starting').length;
  const idle = cards.filter((c) => c.state === 'idle').length;
  const tools = tb ? Object.keys(tb.tools).length : 0;
  const parts = [working > 0 ? `${working} working` : '', idle > 0 ? `${idle} idle` : '', tools > 0 ? `${tools} tool${tools === 1 ? '' : 's'}` : ''].filter(Boolean);
  return parts.join(' · ') || 'Idle';
}

/** The panel's one-line summary: "3 working · 12 answered · 3 tools". */
export function activitySummary(st: UIState, tb?: Toolbox): string {
  let working = 0;
  let answered = 0;
  for (const id of st.requestIds) {
    const s = requestStatus(st.requests[id]);
    if (isInFlight(s)) working++;
    else if (s === 'answered') answered++;
  }
  const tools = tb ? Object.keys(tb.tools).length : 0;
  const parts = [working > 0 ? `${working} working` : '', answered > 0 ? `${answered} answered` : '', tools > 0 ? `${tools} tool${tools === 1 ? '' : 's'}` : ''].filter(Boolean);
  return parts.join(' · ') || 'Idle';
}

/** "4.2 s", "42 s", "1m 05s". */
export function fmtDuration(ms: number, precise = false): string {
  const s = Math.max(0, ms) / 1000;
  if (s < 60) return precise && s < 10 ? `${s.toFixed(1)} s` : `${Math.floor(s)} s`;
  return `${Math.floor(s / 60)}m ${String(Math.floor(s % 60)).padStart(2, '0')}s`;
}
