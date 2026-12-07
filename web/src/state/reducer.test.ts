import { beforeEach, describe, expect, it } from 'vitest';
import fixtureJson from '../fixtures/worked_example.fixture.json';
import type { TraceFile } from '../api';
import { chatThreads, inFlight, initialState, messageRequests, reduce, threadOrder } from './reducer';
import { advance, duration, fold, indexAtTime, ticks, timeAtIndex } from './replay';
import { useStore } from './store';
import type { ChorusEvent } from './types.gen';

const fixture = fixtureJson as unknown as TraceFile;
const events = fixture.events;
const R1 = 'fx:1';
const R2 = 'fx:2';
const R3 = 'fx:6';

describe('reducer over the worked example', () => {
  it('folds to the expected final state', () => {
    const st = fold(events);
    expect(st.count).toBe(events.length);
    expect(st.run).toMatchObject({ scenario: 'worked_example', mode: 'mock', finished: true, reason: 'quiescent' });

    const msgs = st.seqs.map((s) => st.messages[s]);
    expect(st.seqs).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]);
    expect(msgs.filter((m) => !m.is_agent)).toHaveLength(7);
    expect(msgs.filter((m) => m.is_agent).map((m) => [m.seq, m.request_id, m.reply_kind, m.version])).toEqual([
      [4, R2, 'answer', 2],
      [7, R3, 'answer', 6],
      [9, R1, 'answer', 8],
      [11, R1, 'correction', 10],
    ]);

    expect(st.requestIds).toEqual([R1, R2, R3]);
    expect(st.requests[R1]).toMatchObject({ label: 'R1', version: 10, emitted: 10, settled: true, phase: 'answered' });
    expect(st.requests[R3]).toMatchObject({ label: 'R3', thread_id: R2, depends_on: R2 });
    expect(st.agentIds).toEqual(['A1', 'A2']);
    expect(st.requestAgent).toEqual({ [R1]: 'A1', [R2]: 'A2', [R3]: 'A2' });

    expect(st.stale).toEqual([]);
    expect(inFlight(st)).toBe(0);
  });

  it('snapshots the final state', () => {
    expect(fold(events)).toMatchSnapshot();
  });

  it('builds the timeline tracks the spec describes', () => {
    const st = fold(events);
    const marks = (id: string) => st.tracks[id].marks.map((m) => `${m.kind}@${m.t}`);
    expect(marks(R1)).toEqual([
      'amend@4',
      'fold@4.6',
      'amend@14.2',
      'stale@14.2',
      'fold@14.2',
      'answer@19.1',
      'amend@25',
      'fold@25',
      'correction@29.9',
    ]);
    expect(marks(R2)).toEqual(['answer@3']);
    expect(marks(R3)).toEqual(['answer@7']);
    // R1 is worked 0 to 19.1, then again from the late amendment to the correction
    expect(st.tracks[R1].segments.filter((s) => s.to !== s.from)).toEqual([
      { kind: 'working', from: 0, to: 19.1 },
      { kind: 'working', from: 25, to: 29.9 },
    ]);
    expect(threadOrder(st)).toEqual([
      { id: R1, depth: 0 },
      { id: R2, depth: 0 },
      { id: R3, depth: 1 },
    ]);
  });

  it('maps chat messages to their requests', () => {
    const map = messageRequests(fold(events));
    expect(map).toEqual({ 1: R1, 5: R1, 8: R1, 10: R1, 9: R1, 11: R1, 2: R2, 4: R2, 6: R3, 7: R3 });
    expect(map[3]).toBeUndefined(); // chatter
  });

  it("threads every reply, a person's or Chorus's, under the root message", () => {
    const st = fold(events);
    expect(chatThreads(st)).toEqual({
      main: [1, 2, 3, 5, 6, 10],
      // Carol's "include ETH too" (8) replies to message 1, so it sits in that thread with R1's answers
      replies: { 1: [8, 9, 11], 2: [4], 6: [7] },
      rootOf: { 4: 2, 7: 6, 8: 1, 9: 1, 11: 1 },
    });
    // before the correction R1's thread holds two replies; before any reply there is no thread
    const corrAt = events.findIndex((e) => e.type === 'reply_posted' && e.payload.kind === 'correction');
    expect(chatThreads(fold(events, corrAt)).replies[1]).toEqual([8, 9]);
    expect(chatThreads(fold(events, 5)).replies).toEqual({});
  });

  it('keeps an orphan reply from Chorus as a main row, and follows reply_to without a request', () => {
    const st = fold(events);
    const orphan = { ...st.messages[4], seq: 12, request_id: null, reply_to: null };
    const chained = { ...st.messages[4], seq: 13, request_id: 'gone', reply_to: 9 };
    const withBoth = { ...st, seqs: [...st.seqs, 12, 13], messages: { ...st.messages, 12: orphan, 13: chained } };
    const th = chatThreads(withBoth);
    expect(th.main).toContain(12);
    expect(th.replies[1]).toEqual([8, 9, 11, 13]);
  });
});

describe('chatThreads (Slack-style grouping)', () => {
  type M = Parameters<typeof chatThreads>[0]['messages'][number];
  const m = (seq: number, sender: string, extra: Partial<M> = {}): M => ({
    chat_id: 'c',
    seq,
    sender,
    is_agent: sender === 'agent',
    text: `m${seq}`,
    reply_to: null,
    mentions_agent: false,
    request_id: null,
    version: null,
    reply_kind: null,
    t: seq,
    ...extra,
  });
  const chat = (msgs: M[], origins: Record<string, number> = {}) => ({
    seqs: msgs.map((x) => x.seq),
    messages: Object.fromEntries(msgs.map((x) => [x.seq, x])),
    requests: Object.fromEntries(Object.entries(origins).map(([id, origin_seq]) => [id, { id, origin_seq }])) as never,
  });

  it('is one level deep: a reply to a reply belongs to the root, and stays out of the channel', () => {
    const th = chatThreads(chat([m(1, 'User'), m(2, 'Alice', { reply_to: 1 }), m(3, 'Bob', { reply_to: 2 }), m(4, 'User', { reply_to: 3 }), m(5, 'Carol')]));
    expect(th.main).toEqual([1, 5]);
    expect(th.replies).toEqual({ 1: [2, 3, 4] });
    expect(th.rootOf).toEqual({ 2: 1, 3: 1, 4: 1 });
  });

  it("puts every kind of reply from Chorus in the thread of its request's origin root", () => {
    // 1 asks (q1). 4 is a follow-up asked inside the thread (q2, origin 4). 7 cancels q2 from the channel.
    const th = chatThreads(
      chat(
        [
          m(1, 'User'),
          m(2, 'agent', { request_id: 'q1', reply_to: 1, reply_kind: 'answer' }),
          m(3, 'agent', { request_id: 'q1', reply_to: 2, reply_kind: 'correction' }),
          m(4, 'Alice', { reply_to: 2 }),
          m(5, 'agent', { request_id: 'q2', reply_to: 4, reply_kind: 'answer' }),
          m(6, 'agent', { request_id: 'q1', reply_to: 1, reply_kind: 'failure' }),
          m(7, 'Alice'),
          m(8, 'agent', { request_id: 'q2', reply_to: 7, reply_kind: 'cancel_ack' }),
        ],
        { q1: 1, q2: 4 },
      ),
    );
    expect(th.main).toEqual([1, 7]);
    expect(th.replies).toEqual({ 1: [2, 3, 4, 5, 6, 8] });
  });

  it('lists a broadcast reply in the channel as well as in its thread', () => {
    const th = chatThreads(chat([m(1, 'User'), m(2, 'Alice', { reply_to: 1 }), m(3, 'Bob', { reply_to: 2, broadcast: true }), m(4, 'Carol', { broadcast: true })]));
    expect(th.main).toEqual([1, 3, 4]);
    expect(th.replies).toEqual({ 1: [2, 3] });
    expect(th.rootOf).toEqual({ 2: 1, 3: 1 }); // 4 is top-level: its flag means nothing
  });

  it('treats a reply to a message it cannot find as top-level, and a reply under an orphan Chorus message as its thread', () => {
    const th = chatThreads(chat([m(2, 'Alice', { reply_to: 1 }), m(3, 'agent', { request_id: 'gone' }), m(4, 'Bob', { reply_to: 3 })]));
    expect(th.main).toEqual([2, 3]);
    expect(th.replies).toEqual({ 3: [4] });
  });

  it('raises the stale banner at the refusal and clears it at the next reply', () => {
    const staleAt = events.findIndex((e) => e.type === 'gate_verdict' && e.payload.verdict === 'stale');
    const replyAt = events.findIndex((e, i) => i > staleAt && e.type === 'reply_posted' && e.payload.request.id === R1);
    expect(fold(events, staleAt).stale).toEqual([]);
    expect(fold(events, staleAt + 1).stale).toMatchObject([{ request_id: R1, stamp: 5, version: 8 }]);
    expect(fold(events, replyAt).stale).toHaveLength(1);
    expect(fold(events, replyAt + 1).stale).toEqual([]);
    // while refused, the board shows R1 owing a reply
    const mid = fold(events, staleAt + 1).requests[R1];
    expect([mid.version, mid.emitted, mid.settled]).toEqual([8, null, false]);
  });

  it('does not mutate the state it is given', () => {
    let st = initialState();
    for (const ev of events) {
      const before = JSON.stringify(st);
      const next = reduce(st, ev);
      expect(JSON.stringify(st)).toBe(before);
      st = next;
    }
  });

  it('folding to N-1 directly equals folding to N then stepping back, for every N', () => {
    useStore.getState().loadTraceData(fixture);
    for (let n = 1; n <= events.length; n++) {
      useStore.getState().seekIndex(n);
      expect(useStore.getState().replay.state).toEqual(fold(events, n));
      useStore.getState().step(-1);
      expect(useStore.getState().replay.index).toBe(n - 1);
      expect(useStore.getState().replay.state).toEqual(fold(events, n - 1));
    }
  });

  it('incremental folding equals folding from scratch', () => {
    let st = fold(events, 0);
    for (let n = 1; n <= events.length; n++) {
      st = fold(events, n, { state: st, index: n - 1 });
      if (n % 10 === 0 || n === events.length) expect(st).toEqual(fold(events, n));
    }
  });

  it('handles cancel, failure, restart and crash events', () => {
    const st0 = fold(events, events.findIndex((e) => e.type === 'tool_started' && e.payload.request_id === R2) + 1);
    const req = st0.requests[R2];
    const agent = st0.agents.A2;
    const env = { chat_id: 'fx', ts: '' };
    const extra: ChorusEvent[] = [
      { ...env, eid: 900, t: 1.5, type: 'agent_crashed', actor: 'supervisor', payload: { agent: { ...agent, live: false, phase: 'crashed' }, error: 'killed' } },
      { ...env, eid: 901, t: 1.5, type: 'request_restarted', actor: 'supervisor', payload: { request: { ...req, restarts: 1, phase: 'queued' }, agent_id: 'A2' } },
      { ...env, eid: 902, t: 1.8, type: 'request_failed', actor: 'supervisor', payload: { request: { ...req, restarts: 1, status: 'failed', phase: 'failed', settled: true }, reason: 'timed out' } },
      {
        ...env, eid: 903, t: 1.8, type: 'reply_posted', actor: 'sequencer',
        payload: {
          kind: 'failure',
          request: { ...req, restarts: 1, status: 'failed', phase: 'failed', settled: true },
          message: { chat_id: 'fx', seq: 3, sender: 'agent', is_agent: true, text: "I couldn't complete this: timed out.", reply_to: 2, mentions_agent: false, request_id: R2, version: null, reply_kind: 'failure', t: 1.8 },
        },
      },
    ];
    const st = extra.reduce(reduce, st0);
    expect(st.agents.A2.live).toBe(false);
    expect(st.agentGone.A2).toBe(1.5);
    expect(st.tracks[R2].segments).toEqual([
      { kind: 'queued', from: 1, to: 1 },
      { kind: 'working', from: 1, to: 1.5 },
      { kind: 'queued', from: 1.5, to: 1.8 },
    ]);
    expect(st.tracks[R2].marks.map((m) => m.kind)).toEqual(['end']);
    expect(st.requests[R2].phase).toBe('failed');
    expect(st.messages[3].reply_kind).toBe('failure');
  });
});

describe('replay helpers', () => {
  it('maps time to index and back', () => {
    expect(duration(events)).toBeCloseTo(29.9, 6);
    expect(indexAtTime(events, 0)).toBe(0); // the start is the empty chat, even though m1 lands at t=0
    expect(indexAtTime(events, 29.9)).toBe(events.length);
    expect(indexAtTime(events, 100)).toBe(events.length);
    const i = indexAtTime(events, 14.15);
    expect(events[i - 1].type).toBe('answer_submitted');
    expect(timeAtIndex(events, i)).toBeCloseTo(14.1, 6);
    expect(timeAtIndex(events, 0)).toBe(0);
  });

  it('puts a tick at each reply and a red one at the stale verdict', () => {
    const tk = ticks(events);
    expect(tk.filter((t) => t.kind === 'reply').map((t) => t.pos)).toEqual([3, 7, 19.1, 29.9]);
    expect(tk.filter((t) => t.kind === 'stale').map((t) => t.pos)).toEqual([14.2]);
  });

  it('advance stops on the stale verdict only when asked to', () => {
    const a = advance(events, 0, 20, true);
    expect(a.paused).toBe(true);
    expect(a.pos).toBeCloseTo(14.2, 6);
    expect(events[a.index - 1]).toMatchObject({ type: 'gate_verdict', payload: { verdict: 'stale' } });
    // resuming from there does not stop again
    expect(advance(events, a.index, 20, true)).toMatchObject({ paused: false, pos: 20 });
    expect(advance(events, 0, 20, false)).toMatchObject({ paused: false, index: indexAtTime(events, 20) });
  });
});

describe('replay playback in the store', () => {
  beforeEach(() => useStore.getState().loadTraceData(fixture));

  it('opens a trace at the empty start', () => {
    const s = useStore.getState();
    expect(s.tab).toBe('replay');
    expect(s.replay.index).toBe(0);
    expect(s.replay.state.seqs).toEqual([]);
  });

  it('auto-pauses on the stale verdict and resumes past it', () => {
    const s = useStore.getState();
    useStore.setState({ replay: { ...s.replay, playing: true, speed: 8 } });
    for (let i = 0; i < 400 && useStore.getState().replay.playing; i++) useStore.getState().tick(0.05);
    let r = useStore.getState().replay;
    expect(r.playing).toBe(false);
    expect(r.pos).toBeCloseTo(14.2, 6);
    expect(r.state.stale).toHaveLength(1);
    expect(useStore.getState().focus).toMatchObject({ tone: 'bad', pinned: true, caption: 'Refused a stale answer to R1: stamp 5, version 8' });

    useStore.setState({ replay: { ...r, playing: true } });
    for (let i = 0; i < 400 && useStore.getState().replay.playing; i++) useStore.getState().tick(0.05);
    r = useStore.getState().replay;
    expect(r.index).toBe(events.length);
    expect(r.playing).toBe(false);
    expect(r.state.run?.finished).toBe(true);
  });

  it('plays straight through with the toggle off', () => {
    useStore.getState().setPauseOnStale(false);
    useStore.setState({ replay: { ...useStore.getState().replay, playing: true, speed: 8 } });
    let n = 0;
    for (; n < 400 && useStore.getState().replay.playing; n++) useStore.getState().tick(0.05);
    expect(useStore.getState().replay.index).toBe(events.length);
    useStore.getState().setPauseOnStale(true);
  });

  it('scrubs to the start and the end', () => {
    useStore.getState().seekPos(29.9);
    expect(useStore.getState().replay.state.seqs).toHaveLength(11);
    useStore.getState().seekPos(0);
    expect(useStore.getState().replay.state.seqs).toHaveLength(0);
    expect(useStore.getState().replay.state.count).toBe(0);
  });
});
