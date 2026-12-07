#!/usr/bin/env node
// Writes src/fixtures/worked_example.fixture.json: a hand-scripted event trace
// for the worked_example scenario that follows the expected simulator timeline
// in SPEC 10.1. It stands in for traces/worked_example.mock.jsonl until the
// backend can record one. Run with `npm run fixture`.
import { writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const CHAT = 'fx';
const events = [];
const base = Date.parse('2026-12-06T10:00:00.000Z');
const clone = (x) => JSON.parse(JSON.stringify(x));

function emit(t, type, actor, payload) {
  events.push({
    eid: events.length + 1,
    chat_id: CHAT,
    t: Math.round(t * 1e6) / 1e6,
    ts: new Date(base + Math.round(t * 1000)).toISOString(),
    type,
    actor,
    payload: clone(payload),
  });
}

const requests = {};
const agents = {};
const messages = {};
let nextSeq = 1;
let labelN = 0;

function inbound(t, sender, text, reply_to = null) {
  const m = {
    chat_id: CHAT, seq: nextSeq++, sender, is_agent: false, text, reply_to,
    mentions_agent: /@agent/i.test(text), request_id: null, version: null, reply_kind: null, t,
  };
  messages[m.seq] = m;
  emit(t, 'message_logged', 'ingest', { message: m });
  return m;
}
function classify(t, m, kind, target = null, latency_ms = 0) {
  emit(t, 'message_classified', 'router', {
    seq: m.seq, kind, target, confidence: 1.0, method: 'oracle', reason: 'scenario label', latency_ms,
  });
}
function createRequest(t, m, parent = null) {
  const id = `${CHAT}:${m.seq}`;
  const r = {
    id, label: `R${++labelN}`, chat_id: CHAT, thread_id: parent ? parent.thread_id : id,
    depends_on: parent ? parent.id : null, origin_seq: m.seq, requester: m.sender,
    turns: [{ seq: m.seq, sender: m.sender, text: m.text, kind: 'create' }],
    version: m.seq, emitted: null, last_reply_seq: null, status: 'active', phase: 'queued',
    settled: false, low_confidence: false, default_reading: null, restarts: 0,
    created_t: t, started_t: null, updated_t: t,
  };
  requests[id] = r;
  emit(t, 'request_created', 'router', { request: r });
  return r;
}
function amend(t, r, m) {
  r.turns.push({ seq: m.seq, sender: m.sender, text: m.text, kind: 'amend' });
  r.version = m.seq;
  r.settled = false;
  r.updated_t = t;
  if (r.emitted !== null) r.phase = 'correcting';
  emit(t, 'request_amended', 'router', { request: r, by: m.sender, seq: m.seq, cause: 'message' });
}
function spawn(t, r) {
  const id = `A${Object.keys(agents).length + 1}`;
  const a = {
    id, chat_id: CHAT, thread_id: r.thread_id, live: true, phase: 'queued', current_request: null,
    current_tool: null, applied: {}, steps: 0, input_tokens: 0, idle_since_t: null,
  };
  agents[id] = a;
  emit(t, 'agent_spawned', 'supervisor', { agent: a, seeded: false });
  return a;
}
function phase(t, a, p, extra = {}) {
  Object.assign(a, { phase: p, ...extra });
  a.idle_since_t = p === 'idle' ? t : null;
  if (p === 'idle') a.current_request = null;
  if (p !== 'tool') a.current_tool = null;
  emit(t, 'agent_phase', `agent:${a.id}`, { agent: a });
}
function start(t, a, r) {
  r.started_t ??= t;
  r.updated_t = t;
  r.phase = r.emitted === null ? 'working' : 'correcting';
  emit(t, 'request_started', `agent:${a.id}`, { request: r, agent_id: a.id });
  a.current_request = r.id;
}
function fold(t, a, r) {
  const from = a.applied[r.id] ?? 0;
  a.applied[r.id] = r.version;
  emit(t, 'agent_folded', `agent:${a.id}`, { agent: a, request_id: r.id, from_version: from, to_version: r.version });
}
function toolStart(t, a, r, seconds) {
  a.steps += 1;
  phase(t, a, 'tool', { current_tool: 'noop' });
  emit(t, 'tool_started', `agent:${a.id}`, { agent_id: a.id, request_id: r.id, tool: 'noop', args: { seconds } });
}
function toolEnd(t, a, r, seconds) {
  emit(t, 'tool_finished', `agent:${a.id}`, { agent_id: a.id, request_id: r.id, tool: 'noop', ms: seconds * 1000, ok: true });
  phase(t, a, 'thinking');
}
function draft(t, a, r) {
  a.steps += 1;
  phase(t, a, 'submitting');
  emit(t, 'answer_drafted', `agent:${a.id}`, { agent_id: a.id, request_id: r.id, stamp: a.applied[r.id] });
}
function submit(t, a, r, barrier) {
  emit(t, 'answer_submitted', 'sequencer', { agent_id: a.id, request_id: r.id, stamp: a.applied[r.id], barrier });
}
function verdict(t, r, stamp, v) {
  emit(t, 'gate_verdict', 'sequencer', { request_id: r.id, stamp, version: r.version, verdict: v, dep: null });
}
const canonical = (r, stamp) => `${r.label}@${stamp}: ` + r.turns.filter((x) => x.seq <= stamp).map((x) => x.text).join(' | ');
function post(t, r, stamp) {
  const kind = r.emitted === null ? 'answer' : 'correction';
  const m = {
    chat_id: CHAT, seq: nextSeq++, sender: 'agent', is_agent: true, text: canonical(r, stamp),
    reply_to: kind === 'answer' ? r.origin_seq : r.last_reply_seq, mentions_agent: false,
    request_id: r.id, version: stamp, reply_kind: kind, t,
  };
  messages[m.seq] = m;
  Object.assign(r, { emitted: stamp, last_reply_seq: m.seq, phase: 'answered', settled: true, updated_t: t });
  emit(t, 'reply_posted', 'sequencer', { message: m, request: r, kind });
}

// ---- the script: SPEC 10.1, "Expected simulator timeline for worked_example" ----
emit(0, 'run_started', 'system', {
  scenario: 'worked_example', mode: 'mock', seed: 0,
  config: { KEEP_ALIVE_S: 60, MAX_ACTIVE_THREADS_PER_CHAT: 8, MAX_STEPS: 12, REQUEST_DEADLINE_S: 120 },
});

// 0.0  m1 creates R1 (version 1); A1 starts                              seq 1
const m1 = inbound(0, 'Alice', "@agent summarize this week's BTC funding rates");
classify(0, m1, 'NEW');
const R1 = createRequest(0, m1);
const A1 = spawn(0, R1);
start(0, A1, R1); fold(0, A1, R1); phase(0, A1, 'thinking');
toolStart(0, A1, R1, 4.6);

// 1.0  m2 creates R2; A2 starts                                          seq 2
const m2 = inbound(1, 'Bob', "@agent what's ETH trading at?");
classify(1, m2, 'NEW');
const R2 = createRequest(1, m2);
const A2 = spawn(1, R2);
start(1, A2, R2); fold(1, A2, R2); phase(1, A2, 'thinking');
toolStart(1, A2, R2, 2.0);

// 2.0  m3 is chatter                                                     seq 3
const m3 = inbound(2, 'Carol', 'lol bob just open the app');
classify(2, m3, 'CHATTER');

// 3.0  Answer to R2 posted                                               seq 4
toolEnd(3, A2, R2, 2.0);
draft(3, A2, R2); submit(3, A2, R2, 3); verdict(3, R2, 2, 'ok'); post(3, R2, 2);
phase(3, A2, 'idle');

// 4.0  m4 amends R1 to version 5; A1 folds it at 4.6                      seq 5
const m4 = inbound(4, 'Alice', 'actually make it the last 30 days');
classify(4, m4, 'AMEND', R1.id);
amend(4, R1, m4);
emit(4, 'agent_woken', 'router', { agent_id: A1.id, request_id: R1.id });
toolEnd(4.6, A1, R1, 4.6);
fold(4.6, A1, R1);
toolStart(4.6, A1, R1, 4.6);

// 5.0  m5 creates R3 in R2's thread; A2 wakes                             seq 6
const m5 = inbound(5, 'Bob', 'and the same for SOL');
classify(5, m5, 'FOLLOW_UP', R2.id);
const R3 = createRequest(5, m5, R2);
emit(5, 'agent_woken', 'router', { agent_id: A2.id, request_id: R3.id });
phase(5, A2, 'queued');
start(5, A2, R3); fold(5, A2, R3); phase(5, A2, 'thinking');
toolStart(5, A2, R3, 2.0);

// 7.0  Answer to R3 posted                                               seq 7
toolEnd(7, A2, R3, 2.0);
draft(7, A2, R3); submit(7, A2, R3, 6); verdict(7, R3, 6, 'ok'); post(7, R3, 6);
phase(7, A2, 'idle');

// 9.2  A1's second step ends; the refold step (4.9 s) follows the fold at 4.6
toolEnd(9.2, A1, R1, 4.6);
toolStart(9.2, A1, R1, 4.9);

// 14.0 m6 logged; classification takes 0.2 s                              seq 8
const m6 = inbound(14, 'Carol', 'include ETH too', m1.seq);

// 14.1 A1 submits R1 with stamp 5, barrier 8; waits for the router
toolEnd(14.1, A1, R1, 4.9);
draft(14.1, A1, R1); submit(14.1, A1, R1, 8);

// 14.2 m6 amends R1 to version 8; gate refuses: stamp 5, version 8
classify(14.2, m6, 'AMEND', R1.id, 200);
amend(14.2, R1, m6);
emit(14.2, 'agent_woken', 'router', { agent_id: A1.id, request_id: R1.id });
verdict(14.2, R1, 5, 'stale');
fold(14.2, A1, R1); phase(14.2, A1, 'thinking');
toolStart(14.2, A1, R1, 4.9);

// 19.1 Answer to R1 posted with stamp 8                                   seq 9
toolEnd(19.1, A1, R1, 4.9);
draft(19.1, A1, R1); submit(19.1, A1, R1, 8); verdict(19.1, R1, 8, 'ok'); post(19.1, R1, 8);
phase(19.1, A1, 'idle');

// 25.0 m7 amends R1 to version 10                                         seq 10
const m7 = inbound(25, 'Alice', 'wait, hourly averages not daily');
classify(25, m7, 'AMEND', R1.id);
amend(25, R1, m7);
emit(25, 'agent_woken', 'router', { agent_id: A1.id, request_id: R1.id });
phase(25, A1, 'queued');
start(25, A1, R1); fold(25, A1, R1); phase(25, A1, 'thinking');
toolStart(25, A1, R1, 4.9);

// 29.9 Correction to R1 posted with stamp 10                              seq 11
toolEnd(29.9, A1, R1, 4.9);
draft(29.9, A1, R1); submit(29.9, A1, R1, 10); verdict(29.9, R1, 10, 'ok'); post(29.9, R1, 10);
phase(29.9, A1, 'idle');

emit(29.9, 'run_finished', 'system', { reason: 'quiescent' });

const out = { name: 'worked_example.fixture', scenario: 'worked_example', tag: 'fixture', events };
const here = dirname(fileURLToPath(import.meta.url));
writeFileSync(resolve(here, '../src/fixtures/worked_example.fixture.json'), JSON.stringify(out, null, 1) + '\n');
console.log(`wrote ${events.length} events`);
