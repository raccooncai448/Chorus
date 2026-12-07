// The Activity panel: the selectors behind it (status, "now" line, badges, ordering, toolbox) and a render test.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { TraceFile } from '../api';
import fixtureJson from '../fixtures/worked_example.fixture.json';
import { initialState, reduce, type UIState } from '../state/reducer';
import type { ChorusEvent, Request } from '../state/types.gen';
import {
  activityRows,
  activitySummary,
  badgesOf,
  emptyToolbox,
  fmtDuration,
  foldToolbox,
  foldWork,
  nowLine,
  paramsLine,
  requestStatus,
  STALE_TIP,
  toolPhrase,
  toolRows,
  type Toolbox,
  type Work,
} from './logic';
import { resetUserStore, useUser } from './store';
import UserApp from './UserApp';

const events = (fixtureJson as unknown as TraceFile).events;
const CHAT = 'fx';
const R1 = 'fx:1'; // Alice, amended three times, one stale draft, one correction
const R2 = 'fx:2'; // Bob
const R3 = 'fx:6'; // Bob's follow-up of R2

function foldAll(evs: ChorusEvent[]): { st: UIState; work: Work; tb: Toolbox } {
  let st = initialState();
  let work: Work = {};
  let tb = emptyToolbox();
  for (const e of evs) {
    st = reduce(st, e);
    work = foldWork(work, e);
    tb = foldToolbox(tb, e);
  }
  return { st, work, tb };
}

/** Synthetic tool events appended after `base`, with eids that continue from it. */
function maker(base: ChorusEvent[]) {
  let eid = base[base.length - 1].eid;
  const last = base[base.length - 1];
  const ev = (type: string, payload: Record<string, unknown>): ChorusEvent =>
    ({ eid: ++eid, chat_id: CHAT, t: last.t, ts: last.ts, actor: 'agent', type, payload }) as unknown as ChorusEvent;
  return {
    start: (rid: string, tool: string, args: Record<string, unknown> = {}, agent = 'A1') => ev('tool_started', { agent_id: agent, request_id: rid, tool, args }),
    finish: (rid: string, tool: string, ok = true, agent = 'A1') => ev('tool_finished', { agent_id: agent, request_id: rid, tool, ms: 10, ok }),
  };
}

const PRICE_TOOL = {
  name: 'price_history',
  description: 'Daily closes for a ticker.',
  parameters: { type: 'object', properties: { symbol: { type: 'string' }, days: { type: 'integer' } }, required: ['symbol'] },
  code: 'def run(symbol, days=30):\n    return fetch(symbol, days)\n',
};

describe('request status', () => {
  const req = (over: Partial<Request>) => ({ status: 'active', settled: false, phase: 'working', emitted: null, ...over }) as Request;
  it('maps the board row to one word', () => {
    expect(requestStatus(req({ phase: 'queued' }))).toBe('queued');
    expect(requestStatus(req({}))).toBe('working');
    // Amended after an answer went out: the posted answer is being updated.
    expect(requestStatus(req({ emitted: 1, version: 2, phase: 'correcting' }))).toBe('updating');
    expect(requestStatus(req({ emitted: 1, version: 2, phase: 'queued' }))).toBe('updating');
    expect(requestStatus(req({ settled: true, emitted: 1, phase: 'answered' }))).toBe('answered');
    expect(requestStatus(req({ status: 'cancelled', phase: 'cancelled' }))).toBe('cancelled');
    expect(requestStatus(req({ status: 'failed', phase: 'failed' }))).toBe('failed');
  });

  it('follows the fixture: working, then updating after a late amendment, then answered', () => {
    expect(requestStatus(foldAll(events.slice(0, 20)).st.requests[R1])).toBe('working');
    expect(requestStatus(foldAll(events.slice(0, 86)).st.requests[R1])).toBe('updating');
    expect(requestStatus(foldAll(events).st.requests[R1])).toBe('answered');
  });
});

describe('tool phrases', () => {
  it('names the built-ins in plain words', () => {
    expect(toolPhrase('create_tool', PRICE_TOOL)).toBe('Writing a tool · price_history');
    expect(toolPhrase('list_tools', {})).toBe('Checking the toolbox');
    expect(toolPhrase('board_search', { query: 'ETH price' })).toBe('Searching the board · ETH price');
    expect(toolPhrase('board_get', { request_id: R1 }, (id) => (id === R1 ? 'R1' : undefined))).toBe('Reading the board · R1');
    expect(toolPhrase('delegate', { task: 'Get SOL history' })).toBe('Delegating · Get SOL history');
  });
  it('shows a toolbox tool by name with up to two short scalar arguments', () => {
    expect(toolPhrase('price_history', { symbol: 'NVDA', range: '30d', interval: '1d' })).toBe('Using price_history · NVDA, 30d');
    expect(toolPhrase('price_history', { _sub: 2, symbol: 'SOL', opts: { a: 1 }, days: 30 })).toBe('Using price_history · SOL, 30');
    expect(toolPhrase('scratch', { note: 'x'.repeat(40) })).toBe('Using scratch');
    expect(toolPhrase('noop', { seconds: 2 })).toBe('Working…');
  });
});

describe('now line', () => {
  it('reads thinking, a tool in flight, and the check before posting off the fixture', () => {
    const at = (n: number) => {
      const { st, work } = foldAll(events.slice(0, n));
      return nowLine(st, work, R1)?.text;
    };
    expect(at(9)).toBe('Thinking…');
    expect(at(20)).toBe('Working…');
    expect(at(71)).toBe('Checking before posting…');
    expect(at(86)).toBe('Thinking…');
    expect(at(events.length)).toBeUndefined(); // settled: nothing is happening
  });

  it('counts delegate calls in flight and nests sub-agent calls under them only while they run', () => {
    const base = events.slice(0, 36); // R1's first tool call has returned; A1 is thinking
    const m = maker(base);
    const d = [m.start(R1, 'delegate', { task: 'BTC' }), m.start(R1, 'delegate', { task: 'ETH' }), m.start(R1, 'delegate', { task: 'SOL' })];
    const subs = [m.start(R1, 'price_history', { _sub: 1, symbol: 'BTC' }), m.start(R1, 'price_history', { _sub: 2, symbol: 'SOL' })];
    let s = foldAll([...base, ...d, ...subs]);
    expect(nowLine(s.st, s.work, R1)).toEqual({
      text: '3 sub-agents working',
      subs: [
        { key: subs[0].eid, text: 'sub-agent 1 · Using price_history · BTC' },
        { key: subs[1].eid, text: 'sub-agent 2 · Using price_history · SOL' },
      ],
    });

    // One sub-agent's call returns, then two delegates finish.
    const later = [m.finish(R1, 'price_history'), m.finish(R1, 'delegate'), m.finish(R1, 'delegate')];
    s = foldAll([...base, ...d, ...subs, ...later]);
    expect(nowLine(s.st, s.work, R1)?.text).toBe('1 sub-agent working');
    expect(nowLine(s.st, s.work, R1)?.subs.map((x) => x.text)).toEqual(['sub-agent 2 · Using price_history · SOL']);

    // The last delegate returns: nothing of the sub-agents is left, the worker reads the board.
    const end = [m.finish(R1, 'delegate'), m.start(R1, 'board_get', { request_id: R2 })];
    s = foldAll([...base, ...d, ...subs, ...later, ...end]);
    expect(nowLine(s.st, s.work, R1)).toEqual({ text: 'Reading the board · R2', subs: [] });
  });
});

describe('badges, ordering and summary', () => {
  it('badges what happened to a request', () => {
    const { st } = foldAll(events);
    expect(badgesOf(st, R1)).toEqual([
      { key: 'amended', text: 'amended ×3' },
      { key: 'stale', text: 'stale draft discarded', tip: STALE_TIP },
      { key: 'correction', text: 'correction sent' },
    ]);
    expect(badgesOf(st, R3)).toEqual([{ key: 'followup', text: 'follow-up of R2' }]);
    expect(badgesOf(st, R2)).toEqual([]);
    const restarted = { ...st, requests: { ...st.requests, [R2]: { ...st.requests[R2], restarts: 1 } } };
    expect(badgesOf(restarted, R2).map((b) => b.text)).toEqual(['restarted']);
    expect(badgesOf(foldAll(events.slice(0, 40)).st, R1).map((b) => b.text)).toEqual(['amended']);
  });

  it('pins in-flight requests on top, newest first within each group', () => {
    const mid = foldAll(events.slice(0, 61));
    expect(activityRows(mid.st, mid.work).map((r) => [r.label, r.status])).toEqual([
      ['R1', 'working'],
      ['R3', 'answered'],
      ['R2', 'answered'],
    ]);
    expect(activitySummary(mid.st)).toBe('1 working · 2 answered');
    const start = foldAll(events.slice(0, 20));
    expect(activityRows(start.st, start.work).map((r) => r.label)).toEqual(['R2', 'R1']);
    expect(activitySummary(start.st)).toBe('2 working');

    const end = foldAll(events);
    const rows = activityRows(end.st, end.work);
    expect(rows.map((r) => r.label)).toEqual(['R3', 'R2', 'R1']);
    expect(rows[1]).toMatchObject({ requester: 'Bob', agent: 'A2', since: null, answeredMs: 2000, origin: 2, now: null });
    expect(rows[1].title).toContain("what's ETH trading at?");
    expect(activitySummary(end.st)).toBe('3 answered');
    expect(activitySummary(initialState())).toBe('Idle');
  });

  it('formats durations', () => {
    expect(fmtDuration(4200, true)).toBe('4.2 s');
    expect(fmtDuration(4200)).toBe('4 s');
    expect(fmtDuration(42_000, true)).toBe('42 s');
    expect(fmtDuration(65_000)).toBe('1m 05s');
  });
});

describe('toolbox', () => {
  const base = events.slice(0, 20); // R1 (A1) and R2 (A2) are both being worked on
  const m = maker(base);

  it('a tool exists once its create_tool call finishes ok; a failed one never does', () => {
    const start = m.start(R1, 'create_tool', PRICE_TOOL);
    expect(toolRows(foldAll([...base, start]).st, foldAll([...base, start]).tb)).toEqual([]);
    const failed = foldAll([...base, start, m.finish(R1, 'create_tool', false)]);
    expect(Object.keys(failed.tb.tools)).toEqual([]);
    expect(failed.tb.pending).toEqual([]);
    expect(badgesOf(failed.st, R1, failed.tb)).toEqual([]);

    const done = m.finish(R1, 'create_tool');
    const ok = foldAll([...base, start, done]);
    expect(toolRows(ok.st, ok.tb)).toEqual([
      expect.objectContaining({ name: 'price_history', description: 'Daily closes for a ticker.', by: R1, byLabel: 'R1', version: 1, uses: 0, params: 'symbol: string, days?: integer', createdEid: done.eid }),
    ]);
    expect(ok.tb.tools.price_history.code).toContain('def run');
    expect(activitySummary(ok.st, ok.tb)).toBe('2 working · 1 tool');
  });

  it('matches finishes to starts per agent and request, in order', () => {
    const a = m.start(R1, 'create_tool', { ...PRICE_TOOL, name: 'first' });
    const b = m.start(R2, 'create_tool', { ...PRICE_TOOL, name: 'other' }, 'A2');
    const c = m.start(R1, 'create_tool', { ...PRICE_TOOL, name: 'second' });
    // R2's fails; R1's two finish in the order they started: first fails, second succeeds.
    const { st, tb } = foldAll([...base, a, b, c, m.finish(R2, 'create_tool', false, 'A2'), m.finish(R1, 'create_tool', false), m.finish(R1, 'create_tool')]);
    expect(toolRows(st, tb).map((t) => t.name)).toEqual(['second']);
  });

  it('re-creating a name replaces it with the next version; usage counts every call, sub-agents included', () => {
    const evs = [
      m.start(R1, 'create_tool', PRICE_TOOL),
      m.finish(R1, 'create_tool'),
      m.start(R1, 'price_history', { symbol: 'BTC' }),
      m.finish(R1, 'price_history'),
      m.start(R2, 'create_tool', { ...PRICE_TOOL, name: 'news' }, 'A2'),
      m.finish(R2, 'create_tool', true, 'A2'),
      m.start(R2, 'price_history', { symbol: 'ETH' }, 'A2'),
      m.start(R2, 'price_history', { _sub: 1, symbol: 'SOL' }, 'A2'),
      m.start(R2, 'list_tools', {}, 'A2'),
      m.start(R2, 'create_tool', { ...PRICE_TOOL, description: 'Closes, adjusted.' }, 'A2'),
      m.finish(R2, 'create_tool', true, 'A2'),
    ];
    const { st, tb } = foldAll([...base, ...evs]);
    const rows = toolRows(st, tb);
    // Newest first: the replaced price_history is newer than news.
    expect(rows.map((t) => [t.name, t.byLabel, t.version, t.uses])).toEqual([
      ['price_history', 'R2', 2, 3],
      ['news', 'R2', 1, 0],
    ]);
    expect(rows[0].description).toBe('Closes, adjusted.');
    expect(tb.uses.price_history).toBe(3);
    expect(tb.uses.list_tools ?? tb.uses.create_tool).toBeUndefined(); // built-ins are not toolbox tools
    expect(activitySummary(st, tb)).toBe('2 working · 2 tools');
  });

  it('badges "wrote" on the creator and "reused" on a different request that used the tool', () => {
    const evs = [
      m.start(R1, 'create_tool', PRICE_TOOL),
      m.finish(R1, 'create_tool'),
      m.start(R1, 'price_history', { symbol: 'BTC' }),
      m.start(R2, 'price_history', { symbol: 'ETH' }, 'A2'),
    ];
    const { st, tb } = foldAll([...base, ...evs]);
    expect(badgesOf(st, R1, tb).map((b) => b.text)).toEqual(['wrote price_history']);
    expect(badgesOf(st, R2, tb)).toEqual([{ key: 'reused:price_history', text: 'reused price_history' }]);
    expect(activityRows(st, foldAll([...base, ...evs]).work, tb).find((r) => r.label === 'R2')?.now?.text).toBe('Using price_history · ETH');
  });

  it('renders a JSON Schema on one line', () => {
    expect(paramsLine(PRICE_TOOL.parameters)).toBe('symbol: string, days?: integer');
    expect(paramsLine(null)).toBe('');
    expect(paramsLine({ type: 'object' })).toBe('');
  });
});

vi.mock('../api', async (orig) => {
  const real = await orig<typeof import('../api')>();
  class FakeSocket {
    constructor(_id: string, _since: number, _onEvent: unknown, onStatus: (s: string) => void) {
      onStatus('open');
    }
    close() {}
  }
  return {
    ...real,
    ChatSocket: FakeSocket,
    api: {
      ...real.api,
      config: vi.fn(async () => ({ live_available: false, router_model: '', agent_model: '', defaults: {}, market_data: 'none' })),
      createUserChat: vi.fn(async () => ({ chat_id: 'fx' })),
      deleteChat: vi.fn(async () => undefined),
    },
  };
});

describe('activity panel', () => {
  beforeEach(() => {
    sessionStorage.clear();
    resetUserStore();
    window.innerWidth = 1024;
  });

  const mount = async () => {
    const view = render(<UserApp />);
    await waitFor(() => expect(useUser.getState().chatId).toBe('fx'));
    return view;
  };
  const feed = (evs: ChorusEvent[]) => act(() => useUser.getState().ingest(evs));
  const labels = () => screen.getAllByTestId('activity-row').map((r) => r.getAttribute('data-request'));

  it('toggles from the header, starts empty, and remembers being open', async () => {
    const view = await mount();
    expect(screen.queryByTestId('activity-panel')).toBeNull();
    expect(screen.getByTestId('user-data-note').textContent).toBe('No market-data key configured');
    const button = screen.getByTestId('activity-button');
    fireEvent.click(button);
    expect(button.getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByTestId('activity-empty').textContent).toBe('No requests yet.Ask Chorus something.');
    expect(screen.getByTestId('toolbox-empty').textContent).toBe('Empty. Chorus writes its own tools as it needs them, and every worker can reuse them.');
    expect(screen.getByTestId('activity-summary').textContent).toBe('Idle');
    const link = screen.getByTestId('system-view-link');
    expect([link.textContent, link.getAttribute('href'), link.getAttribute('target')]).toEqual(['Full system view ↗', '/', '_blank']);
    expect(sessionStorage.getItem('chorus.user.activity')).toBe('1');

    // A reload (same session) finds it open; closing forgets it.
    view.unmount();
    resetUserStore();
    await mount();
    fireEvent.click(screen.getByTestId('activity-close'));
    expect(screen.queryByTestId('activity-panel')).toBeNull();
    expect(sessionStorage.getItem('chorus.user.activity')).toBeNull();
  });

  it('lists requests live with status, now line, sub-agents, badges and the toolbox', async () => {
    await mount();
    fireEvent.click(screen.getByTestId('activity-button'));
    const base = events.slice(0, 61);
    feed(base);
    expect(labels()).toEqual(['R1', 'R3', 'R2']);
    expect(screen.getByTestId('activity-summary').textContent).toBe('1 working · 2 answered');
    const r1 = () => screen.getAllByTestId('activity-row')[0];
    expect(within(r1()).getByTestId('activity-status').textContent).toBe('Working');
    expect(within(r1()).getByTestId('activity-now').textContent).toBe('Working…');
    expect(within(r1()).getByTestId('activity-meta').textContent).toContain('A1');
    const r2 = screen.getAllByTestId('activity-row')[2];
    expect(within(r2).getByTestId('activity-status').getAttribute('data-status')).toBe('answered');
    expect(within(r2).getByTestId('activity-meta').textContent).toBe('A2 · answered in 2.0 s');
    expect(within(r2).queryByTestId('activity-now')).toBeNull();
    expect(within(screen.getAllByTestId('activity-row')[1]).getByTestId('activity-badge').textContent).toBe('follow-up of R2');

    // The worker writes a tool, fans out to two sub-agents that use it, and reads the board.
    const m = maker(base);
    feed([m.finish(R1, 'noop'), m.start(R1, 'create_tool', PRICE_TOOL)]);
    expect(within(r1()).getByTestId('activity-now').textContent).toBe('Writing a tool · price_history');
    expect(screen.queryByTestId('toolbox')).toBeNull();
    feed([
      m.finish(R1, 'create_tool'),
      m.start(R1, 'delegate', { task: 'BTC' }),
      m.start(R1, 'delegate', { task: 'SOL' }),
      m.start(R1, 'price_history', { _sub: 2, symbol: 'SOL', range: '30d' }),
    ]);
    expect(within(r1()).getByTestId('activity-now').textContent).toContain('2 sub-agents working');
    expect(within(r1()).getAllByTestId('activity-sub').map((s) => s.textContent)).toEqual(['sub-agent 2 · Using price_history · SOL, 30d']);
    expect(within(r1()).getAllByTestId('activity-badge').map((b) => b.textContent)).toEqual(['amended', 'wrote price_history']);
    expect(screen.getByTestId('activity-summary').textContent).toBe('1 working · 2 answered · 1 tool');
    expect(screen.getByTestId('toolbox-title').textContent).toBe('Toolbox · 1');
    expect(screen.getByTestId('toolbox-meta').textContent).toBe('by R1 · used 1×');

    // A tool row expands to its parameters and code.
    expect(screen.queryByTestId('toolbox-detail')).toBeNull();
    fireEvent.click(screen.getByTestId('toolbox-row'));
    expect(screen.getByTestId('toolbox-params').textContent).toContain('symbol: string, days?: integer');
    expect(screen.getByTestId('toolbox-code').textContent).toContain('def run(symbol, days=30)');

    feed([m.finish(R1, 'price_history'), m.finish(R1, 'delegate'), m.finish(R1, 'delegate'), m.start(R1, 'board_get', { request_id: R2 })]);
    expect(within(r1()).getByTestId('activity-now').textContent).toBe('Reading the board · R2');
    expect(within(r1()).queryByTestId('activity-sub')).toBeNull();

    // The stale badge explains itself.
    feed(events.slice(61).map((e) => ({ ...e, eid: e.eid + 1000 })) as ChorusEvent[]);
    expect(screen.getByTestId('activity-summary').textContent).toBe('3 answered · 1 tool');
    const stale = screen.getAllByTestId('activity-badge').find((b) => b.getAttribute('data-badge') === 'stale');
    expect(stale?.getAttribute('title')).toBe(STALE_TIP);
  });

  it('a request row opens its thread; narrow windows show one panel at a time, Escape closes the last opened', async () => {
    await mount();
    feed(events);
    fireEvent.click(screen.getByTestId('activity-button'));
    fireEvent.click(screen.getAllByTestId('activity-row')[1]); // R2, asked in message 2
    expect(screen.getByTestId('user-thread-pane').getAttribute('data-thread')).toBe('2');
    expect(useUser.getState().jump).toMatchObject({ seq: 2, host: null });
    expect(screen.queryByTestId('activity-panel')).toBeNull(); // narrow: the thread took its place
    fireEvent.click(screen.getByTestId('activity-button'));
    expect(screen.queryByTestId('user-thread-pane')).toBeNull();

    // Wide enough for both: they sit side by side, and Escape closes the most recent first.
    window.innerWidth = 1440;
    fireEvent.click(screen.getAllByTestId('activity-row')[2]); // R1
    expect(screen.getByTestId('user-thread-pane').getAttribute('data-thread')).toBe('1');
    expect(screen.getByTestId('activity-panel')).toBeTruthy();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByTestId('user-thread-pane')).toBeNull();
    expect(screen.getByTestId('activity-panel')).toBeTruthy();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByTestId('activity-panel')).toBeNull();

    // Thread first, then the panel: Escape takes the panel first. Shrinking keeps the newer one.
    act(() => useUser.getState().openThread(1));
    fireEvent.click(screen.getByTestId('activity-button'));
    window.innerWidth = 1200;
    fireEvent(window, new Event('resize'));
    expect(screen.queryByTestId('user-thread-pane')).toBeNull();
    expect(screen.getByTestId('activity-panel')).toBeTruthy();
  });

  it('a reset starts a new chat with nothing in the panel', async () => {
    await mount();
    const m = maker(events);
    feed([...events, m.start(R1, 'create_tool', PRICE_TOOL), m.finish(R1, 'create_tool')]);
    expect(Object.keys(useUser.getState().toolbox.tools)).toEqual(['price_history']);
    await act(() => useUser.getState().reset());
    expect(useUser.getState().toolbox).toEqual(emptyToolbox());
    expect(useUser.getState().work).toEqual({});
  });
});
