// UI state is a fold of events (SPEC 9.2). `reduce` is pure and copy-on-write:
// it never mutates the state it is given, and it uses nothing but the event.
// Request and agent rows arrive whole in the payloads and are only upserted;
// everything else here (timeline tracks, the stale banner) is a
// display projection derived from the same events.
import type { AgentInfo, ChorusEvent, Message, Request } from './types.gen';

export type MarkKind = 'amend' | 'fold' | 'stale' | 'answer' | 'correction' | 'end';

export interface Mark {
  kind: MarkKind;
  t: number;
  eid: number;
  note: string;
}

export interface Segment {
  kind: 'queued' | 'working';
  from: number;
  to: number | null; // null while open
}

export interface Track {
  id: string;
  segments: Segment[];
  marks: Mark[];
}

export interface Classification {
  seq: number;
  kind: string;
  target: string | null;
  method: string;
  confidence: number;
  reason: string;
  latency_ms: number;
}

export interface StaleBanner {
  request_id: string;
  stamp: number;
  version: number;
  eid: number;
  t: number;
}

export interface RunInfo {
  scenario: string | null;
  mode: string;
  seed: number | null;
  config: Record<string, unknown>;
  finished: boolean;
  reason: string | null;
}

export type BoardCell = 'version' | 'posted' | 'agent' | 'phase';

export interface UIState {
  chatId: string | null;
  count: number; // events folded so far
  lastEid: number;
  t0: number | null; // t of the chat's first event; the timeline's origin
  now: number; // t of the latest event
  run: RunInfo | null;
  messages: Record<number, Message>;
  seqs: number[]; // ascending
  requests: Record<string, Request>;
  requestIds: string[]; // creation order
  agents: Record<string, AgentInfo>;
  agentIds: string[]; // spawn order
  agentGone: Record<string, number>; // agent id -> t it retired or crashed
  requestAgent: Record<string, string>; // request id -> last agent that started it
  classified: Record<number, Classification>;
  tracks: Record<string, Track>;
  cellT: Record<string, Partial<Record<BoardCell, number>>>; // when a board cell last changed
  stale: StaleBanner[]; // refusals not yet followed by a reply for that request
}

export function initialState(): UIState {
  return {
    chatId: null,
    count: 0,
    lastEid: 0,
    t0: null,
    now: 0,
    run: null,
    messages: {},
    seqs: [],
    requests: {},
    requestIds: [],
    agents: {},
    agentIds: [],
    agentGone: {},
    requestAgent: {},
    classified: {},
    tracks: {},
    cellT: {},
    stale: [],
  };
}

function touch(n: UIState, rid: string, cell: BoardCell, t: number) {
  n.cellT = { ...n.cellT, [rid]: { ...n.cellT[rid], [cell]: t } };
}

function upsertRequest(n: UIState, r: Request, t: number) {
  const old = n.requests[r.id];
  if (!old) n.requestIds = [...n.requestIds, r.id];
  else {
    if (old.version !== r.version) touch(n, r.id, 'version', t);
    if (old.emitted !== r.emitted) touch(n, r.id, 'posted', t);
    if (old.phase !== r.phase) touch(n, r.id, 'phase', t);
  }
  n.requests = { ...n.requests, [r.id]: r };
}

function upsertAgent(n: UIState, a: AgentInfo) {
  if (!n.agents[a.id]) n.agentIds = [...n.agentIds, a.id];
  n.agents = { ...n.agents, [a.id]: a };
}

function upsertMessage(n: UIState, m: Message) {
  if (!n.messages[m.seq]) n.seqs = [...n.seqs, m.seq].sort((a, b) => a - b);
  n.messages = { ...n.messages, [m.seq]: m };
}

/** Copy a track, close its open segment at t, then let `edit` add to the copy. */
function editTrack(n: UIState, rid: string, t: number, close: boolean, edit?: (tr: Track) => void) {
  const old = n.tracks[rid] ?? { id: rid, segments: [], marks: [] };
  const tr: Track = {
    id: rid,
    segments: old.segments.map((s) => (close && s.to === null ? { ...s, to: t } : s)),
    marks: [...old.marks],
  };
  edit?.(tr);
  n.tracks = { ...n.tracks, [rid]: tr };
}

const isOpen = (tr: Track | undefined) => !!tr && tr.segments.some((s) => s.to === null);

export function reduce(s: UIState, ev: ChorusEvent): UIState {
  const t = ev.t;
  const n: UIState = {
    ...s,
    chatId: ev.chat_id,
    count: s.count + 1,
    lastEid: ev.eid,
    t0: s.t0 ?? t,
    now: Math.max(s.now, t),
  };

  switch (ev.type) {
    case 'run_started':
      n.run = { ...ev.payload, finished: false, reason: null };
      break;
    case 'run_finished':
      n.run = {
        ...(s.run ?? { scenario: null, mode: 'mock', seed: null, config: {} }),
        finished: true,
        reason: ev.payload.reason,
      };
      break;

    case 'message_logged':
      upsertMessage(n, ev.payload.message);
      break;

    case 'message_classified': {
      const p = ev.payload;
      n.classified = { ...s.classified, [p.seq]: { ...p } };
      break;
    }

    case 'request_created': {
      const r = ev.payload.request;
      upsertRequest(n, r, t);
      editTrack(n, r.id, t, true, (tr) => tr.segments.push({ kind: 'queued', from: t, to: null }));
      break;
    }

    case 'request_amended': {
      const r = ev.payload.request;
      const p = ev.payload;
      upsertRequest(n, r, t);
      const reopen = !isOpen(s.tracks[r.id]) && r.status === 'active';
      editTrack(n, r.id, t, false, (tr) => {
        // An amendment to a settled request waits for its agent again.
        if (reopen) tr.segments.push({ kind: 'queued', from: t, to: null });
        tr.marks.push({
          kind: 'amend',
          t,
          eid: ev.eid,
          note:
            p.cause === 'dependency'
              ? `${r.label} re-opened at version ${r.version}: an earlier request changed`
              : `${p.by} amended ${r.label} to version ${r.version}`,
        });
      });
      break;
    }

    case 'request_started': {
      const r = ev.payload.request;
      upsertRequest(n, r, t);
      if (s.requestAgent[r.id] !== ev.payload.agent_id) {
        n.requestAgent = { ...s.requestAgent, [r.id]: ev.payload.agent_id };
        touch(n, r.id, 'agent', t);
      }
      editTrack(n, r.id, t, true, (tr) => tr.segments.push({ kind: 'working', from: t, to: null }));
      break;
    }

    case 'request_restarted': {
      const r = ev.payload.request;
      upsertRequest(n, r, t);
      editTrack(n, r.id, t, true, (tr) => tr.segments.push({ kind: 'queued', from: t, to: null }));
      break;
    }

    case 'request_cancelled':
    case 'request_failed': {
      const r = ev.payload.request;
      upsertRequest(n, r, t);
      const note =
        ev.type === 'request_cancelled'
          ? `${r.label} cancelled by ${ev.payload.by}`
          : `${r.label} failed: ${ev.payload.reason}`;
      editTrack(n, r.id, t, true, (tr) => tr.marks.push({ kind: 'end', t, eid: ev.eid, note }));
      break;
    }

    case 'agent_spawned':
    case 'agent_phase':
      upsertAgent(n, ev.payload.agent);
      break;

    case 'agent_folded': {
      const p = ev.payload;
      upsertAgent(n, p.agent);
      // The first fold just reads the request; only later ones fold an update in.
      if (p.from_version > 0 && p.to_version > p.from_version) {
        const label = n.requests[p.request_id]?.label ?? p.request_id;
        editTrack(n, p.request_id, t, false, (tr) =>
          tr.marks.push({
            kind: 'fold',
            t,
            eid: ev.eid,
            note: `${p.agent.id} folded version ${p.to_version} into ${label}`,
          }),
        );
      }
      break;
    }

    case 'agent_retired':
    case 'agent_crashed':
      upsertAgent(n, ev.payload.agent);
      n.agentGone = { ...s.agentGone, [ev.payload.agent.id]: t };
      break;

    case 'gate_verdict': {
      const p = ev.payload;
      if (p.verdict === 'stale') {
        const label = n.requests[p.request_id]?.label ?? p.request_id;
        n.stale = [
          ...s.stale,
          { request_id: p.request_id, stamp: p.stamp, version: p.version, eid: ev.eid, t },
        ];
        editTrack(n, p.request_id, t, false, (tr) =>
          tr.marks.push({
            kind: 'stale',
            t,
            eid: ev.eid,
            note: `Refused a stale answer to ${label}: stamp ${p.stamp}, version ${p.version}`,
          }),
        );
      }
      break;
    }

    case 'reply_posted': {
      const { message: m, request: r, kind } = ev.payload;
      upsertMessage(n, m);
      upsertRequest(n, r, t);
      if (s.stale.some((b) => b.request_id === r.id)) n.stale = s.stale.filter((b) => b.request_id !== r.id);
      if (kind === 'answer' || kind === 'correction') {
        editTrack(n, r.id, t, true, (tr) =>
          tr.marks.push({
            kind,
            t,
            eid: ev.eid,
            note: `${kind === 'answer' ? 'Answer' : 'Correction'} to ${r.label} posted at stamp ${m.version}`,
          }),
        );
      }
      break;
    }

    case 'agent_woken':
    case 'tool_started':
    case 'tool_finished':
    case 'answer_drafted':
    case 'answer_submitted':
      break;
  }
  return n;
}

// ---- selectors shared by components ----

export function inFlight(s: UIState): number {
  return s.requestIds.filter((id) => s.requests[id].status === 'active' && !s.requests[id].settled).length;
}

/** Requests in display order: threads in creation order, follow-ups under their root. */
export function threadOrder(s: UIState): { id: string; depth: number }[] {
  const out: { id: string; depth: number }[] = [];
  const roots = s.requestIds.filter((id) => s.requests[id].thread_id === id || !s.requests[s.requests[id].thread_id]);
  for (const root of roots) {
    out.push({ id: root, depth: 0 });
    for (const id of s.requestIds) {
      if (id !== root && s.requests[id].thread_id === root) out.push({ id, depth: 1 });
    }
  }
  return out;
}

/** seq of every chat message -> the request it belongs to (creating or amending turn, or a reply). */
export function messageRequests(s: UIState): Record<number, string> {
  const out: Record<number, string> = {};
  for (const id of s.requestIds) for (const turn of s.requests[id].turns) if (turn.kind !== 'dep_changed') out[turn.seq] = id;
  for (const seq of s.seqs) {
    const m = s.messages[seq];
    if (m.request_id) out[seq] = m.request_id;
  }
  return out;
}

export interface ChatThreads {
  /** Channel rows in seq order: every top-level message, plus thread replies that were also sent to the channel. */
  main: number[];
  /** Root message seq -> every reply in its thread (people and Chorus alike), in seq order. */
  replies: Record<number, number[]>;
  /** Thread reply seq -> the root of its thread. Top-level messages are not in here. */
  rootOf: Record<number, number>;
}

/**
 * Split the chat into channel rows and threads, the way Slack does. This is the
 * one grouping both views use.
 *
 * Threads are one level deep and rooted at a top-level message. A message with
 * `reply_to` belongs to the thread of the root reached by walking `reply_to` up
 * to a message that has none. A reply from Chorus (answer, correction, cancel
 * acknowledgement, failure) belongs to the thread of its request's origin
 * message, so a follow-up asked inside a thread is answered in that thread.
 * A thread reply shows only in its thread unless it is a `broadcast`
 * ("also send to the channel"), which is listed in `main` as well.
 */
export function chatThreads(s: Pick<UIState, 'seqs' | 'messages' | 'requests'>): ChatThreads {
  const main: number[] = [];
  const replies: Record<number, number[]> = {};
  const rootOf: Record<number, number> = {};
  // Parents come before their replies, so each parent's root is known by the time it is needed.
  const rootFor = (seq: number | null | undefined, self: number): number | null =>
    seq === null || seq === undefined || seq === self || !s.messages[seq] ? null : (rootOf[seq] ?? seq);
  for (const seq of s.seqs) {
    const m = s.messages[seq];
    let root: number | null = null;
    if (m.is_agent && m.request_id) root = rootFor(s.requests[m.request_id]?.origin_seq, seq);
    if (root === null) root = rootFor(m.reply_to, seq);
    if (root === null) {
      main.push(seq);
      continue;
    }
    rootOf[seq] = root;
    (replies[root] ??= []).push(seq);
    if (m.broadcast) main.push(seq);
  }
  return { main, replies, rootOf };
}
