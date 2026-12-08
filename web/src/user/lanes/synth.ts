// Synthetic event streams for the lanes tests (and for looking at the view without a live run).
import type { ChorusEvent } from '../../state/types.gen';

export interface Synth {
  events: ChorusEvent[];
  at: (t: number) => Synth;
  msg: (seq: number, sender: string, text: string) => Synth;
  create: (rid: string, label: string, requester: string, text: string, seq: number, thread?: string) => Synth;
  spawn: (agent: string, thread: string) => Synth;
  start: (rid: string, agent: string) => Synth;
  phase: (agent: string, phase: string, rid?: string | null, tool?: string | null) => Synth;
  toolStart: (agent: string, rid: string, tool: string, args?: Record<string, unknown>) => Synth;
  toolEnd: (agent: string, rid: string, tool: string, ok?: boolean) => Synth;
  verdict: (rid: string, verdict: string) => Synth;
  posted: (rid: string, kind?: string) => Synth;
  amend: (rid: string, by: string) => Synth;
  cancel: (rid: string, by: string) => Synth;
  retire: (agent: string) => Synth;
  /** A whole request on a fresh agent: queue, think, run `tool` for `toolSecs`, think, gate, post. */
  job: (n: number, requester: string, opts?: { think?: number; tool?: string; toolSecs?: number }) => Synth;
}

export function synth(chat = 'c1', base = Date.parse('2026-01-05T10:00:00Z')): Synth {
  let eid = 0;
  let t = 0;
  const events: ChorusEvent[] = [];
  const reqs: Record<string, Record<string, unknown>> = {};
  const threads: Record<string, string> = {};
  const push = (type: string, payload: unknown, at = t) => {
    events.push({ eid: ++eid, chat_id: chat, t: at, ts: new Date(base + at * 1000).toISOString(), actor: 'chat', type, payload } as unknown as ChorusEvent);
  };
  const agent = (id: string, phase: string, rid: string | null = null, tool: string | null = null) => ({
    id,
    chat_id: chat,
    thread_id: threads[id] ?? '',
    live: true,
    phase,
    current_request: rid,
    current_tool: tool,
    applied: {},
    steps: 0,
    input_tokens: 0,
    idle_since_t: null,
  });
  const s: Synth = {
    events,
    at(v) {
      t = v;
      return s;
    },
    msg(seq, sender, text) {
      push('message_logged', { message: { chat_id: chat, seq, sender, is_agent: false, text, reply_to: null, mentions_agent: true, request_id: null, version: null, reply_kind: null, t } });
      return s;
    },
    create(rid, label, requester, text, seq, thread = rid) {
      reqs[rid] = { id: rid, label, chat_id: chat, thread_id: thread, depends_on: null, origin_seq: seq, requester, turns: [{ seq, sender: requester, text, kind: 'create' }], version: 1, status: 'active', phase: 'queued', settled: false, created_t: t };
      push('request_created', { request: reqs[rid] });
      return s;
    },
    spawn(id, thread) {
      threads[id] = thread;
      push('agent_spawned', { agent: agent(id, 'queued'), seeded: false });
      return s;
    },
    start(rid, id) {
      push('request_started', { request: reqs[rid], agent_id: id });
      return s;
    },
    phase(id, phase, rid = null, tool = null) {
      push('agent_phase', { agent: agent(id, phase, rid, tool) });
      return s;
    },
    toolStart(id, rid, tool, args = {}) {
      push('tool_started', { agent_id: id, request_id: rid, tool, args });
      return s;
    },
    toolEnd(id, rid, tool, ok = true) {
      push('tool_finished', { agent_id: id, request_id: rid, tool, ms: 1, ok });
      return s;
    },
    verdict(rid, verdict) {
      push('gate_verdict', { request_id: rid, stamp: 1, version: 1, verdict, dep: null });
      return s;
    },
    posted(rid, kind = 'answer') {
      push('reply_posted', { message: { chat_id: chat, seq: 1000 + eid, sender: 'agent', is_agent: true, text: 'done', reply_to: null, mentions_agent: false, request_id: rid, version: 1, reply_kind: kind, t }, request: reqs[rid], kind });
      return s;
    },
    amend(rid, by) {
      push('request_amended', { request: reqs[rid], by, seq: 0, cause: 'message' });
      return s;
    },
    cancel(rid, by) {
      push('request_cancelled', { request: reqs[rid], by, seq: 0 });
      return s;
    },
    retire(id) {
      push('agent_retired', { agent: agent(id, 'retired'), reason: 'idle' });
      return s;
    },
    job(n, requester, opts = {}) {
      const rid = `${chat}:${n}`;
      const a = `A${n}`;
      const t0 = t;
      const think = opts.think ?? 1;
      const tool = opts.tool ?? 'wait_timer';
      const toolSecs = opts.toolSecs ?? 5;
      s.msg(n, requester, `@Chorus job ${n}`).create(rid, `R${n}`, requester, `@Chorus job ${n}`, n).spawn(a, rid).start(rid, a);
      s.at(t0 + 0.2).phase(a, 'thinking', rid);
      s.at(t0 + 0.2 + think).phase(a, 'tool', rid, tool).toolStart(a, rid, tool);
      s.at(t0 + 0.2 + think + toolSecs).toolEnd(a, rid, tool).phase(a, 'thinking', rid);
      s.at(t0 + 0.2 + 2 * think + toolSecs).phase(a, 'submitting', rid);
      s.at(t0 + 0.4 + 2 * think + toolSecs).verdict(rid, 'ok').posted(rid).phase(a, 'idle');
      s.at(t0);
      return s;
    },
  };
  return s;
}

/** 50 agents started within a second, finishing in a wave (like the `test_parallel` trace). */
export function parallel50(chat = 'c1'): ChorusEvent[] {
  const names = ['Alice', 'Bob', 'Carol', 'Dave', 'Erin', 'Frank', 'Grace', 'Heidi', 'Ivan', 'Judy'];
  const s = synth(chat);
  for (let i = 0; i < 50; i++) s.at(i * 0.02).job(i + 1, names[i % 10], { think: 1 + (i % 7) * 0.3, toolSecs: 5 + (i % 5) * 5 });
  return s.events.sort((a, b) => a.t - b.t || a.eid - b.eid).map((e, i) => ({ ...e, eid: i + 1 }));
}
