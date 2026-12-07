// "Play trace": the dropdown, the locked trace chat with its banner, and the way out.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ChorusEvent, Message, Request } from '../state/types.gen';
import { initials } from './bits';
import { otherSenders, traceStatus } from './logic';
import { resetUserStore, useUser } from './store';
import UserApp from './UserApp';

const DEMOS = [
  { name: 'test_basic_preemption', title: 'Basic preemption', description: 'A follow-up arrives while Chorus is still answering.', steps: 2 },
  { name: 'test_parallel', title: 'Parallel', description: 'Ten traders ask at once.', steps: 7 },
];
const LOCKED = 'Input is locked while a trace plays';
const sockets: string[] = [];
let live = true;
let chats = 0;

vi.mock('../api', async (orig) => {
  const real = await orig<typeof import('../api')>();
  class FakeSocket {
    constructor(id: string, _since: number, _onEvent: unknown, onStatus: (s: string) => void) {
      sockets.push(id);
      onStatus('open');
    }
    close() {}
  }
  return {
    ...real,
    ChatSocket: FakeSocket,
    api: {
      ...real.api,
      config: vi.fn(async () => ({ live_available: live, coworkers_available: true, router_model: '', agent_model: '', defaults: {} })),
      createUserChat: vi.fn(async () => ({ chat_id: `c${++chats}` })),
      postMessage: vi.fn(async () => ({ seq: 1, eid: 1 })),
      deleteChat: vi.fn(async () => undefined),
      demos: vi.fn(async () => ({ demos: DEMOS })),
      playDemo: vi.fn(async () => ({ chat_id: 'chat7' })),
    },
  };
});

const TRACE = 'test_parallel';
let eid = 0;
const ev = (type: string, payload: unknown, actor = 'chat'): ChorusEvent =>
  ({ eid: ++eid, chat_id: 'chat7', t: eid, ts: new Date(Date.parse('2026-01-05T10:42:00') + eid * 1000).toISOString(), actor, type, payload }) as unknown as ChorusEvent;
const runStarted = () => ev('run_started', { scenario: TRACE, mode: 'live', seed: null, config: {} }, 'system');
function logged(seq: number, sender: string, text: string, extra: Partial<Message> = {}): ChorusEvent {
  const message = { chat_id: 'chat7', seq, sender, is_agent: sender === 'agent', text, reply_to: null, mentions_agent: /@chorus\b/i.test(text), request_id: null, version: null, reply_kind: null, t: seq, ...extra };
  return ev('message_logged', { message });
}
const request = (id: string, origin: number, requester: string, done = false) =>
  ({ id, label: 'R1', chat_id: 'chat7', thread_id: id, origin_seq: origin, requester, turns: [], status: done ? 'answered' : 'active', settled: done, version: 1 }) as unknown as Request;

const feed = (evs: ChorusEvent[]) => act(() => useUser.getState().ingest(evs));
const frame = (f: Record<string, unknown>) => act(() => useUser.getState().frame(f));
const input = (id: string) => screen.getByTestId(id) as HTMLTextAreaElement;

describe('trace helpers', () => {
  it('words the banner status', () => {
    expect(traceStatus({ status: 'playing', step: 3, steps: 7 }, true)).toBe('Playing · 3 of 7 messages sent');
    expect(traceStatus({ status: 'playing', step: 0, steps: 1 }, false)).toBe('Playing · 0 of 1 message sent');
    expect(traceStatus({ status: 'playing', step: 7, steps: 7 }, false)).toBe('All 7 messages sent · waiting for Chorus');
    expect(traceStatus({ status: 'finished', step: 7, steps: 7 }, true)).toBe('All 7 messages sent · waiting for Chorus');
    expect(traceStatus({ status: 'finished', step: 7, steps: 7 }, false)).toBe('Finished');
    // No progress frame yet (e.g. just after a reload).
    expect(traceStatus(null, false)).toBe('Playing');
    expect(traceStatus(null, false, true)).toBe('Finished');
  });

  it('gives any sender an avatar label, and finds senders outside the usual cast', () => {
    expect(['Alice', 'Trader 1', 'Trader 10', 'erin', '', '42'].map(initials)).toEqual(['A', 'T1', 'T10', 'E', '?', '4']);
    const messages = { 1: { sender: 'Trader 2', is_agent: false }, 2: { sender: 'agent', is_agent: true }, 3: { sender: 'Erin', is_agent: false }, 4: { sender: 'Trader 2', is_agent: false }, 5: { sender: 'User', is_agent: false } };
    expect(otherSenders({ seqs: [1, 2, 3, 4, 5], messages } as never, ['User'])).toEqual(['Trader 2', 'Erin']);
  });
});

describe('play trace', () => {
  beforeEach(() => {
    sessionStorage.clear();
    resetUserStore();
    sockets.length = 0;
    live = true;
    chats = 0;
    eid = 0;
    window.innerWidth = 1440;
  });

  const mount = async () => {
    render(<UserApp />);
    await waitFor(() => expect(useUser.getState().chatId).toBe('c1'));
    await waitFor(() => expect(useUser.getState().demos).toHaveLength(2));
  };
  const play = async () => {
    fireEvent.click(screen.getByTestId('trace-button'));
    fireEvent.click(screen.getAllByTestId('trace-option')[1]);
    await waitFor(() => expect(useUser.getState().chatId).toBe('chat7'));
  };

  it('lists the traces and plays one in the chat the server made', async () => {
    const { api } = await import('../api');
    await mount();
    expect(screen.queryByTestId('trace-banner')).toBeNull();
    expect(screen.getAllByTestId('user-suggestion').length).toBeGreaterThan(0);
    const button = screen.getByTestId('trace-button') as HTMLButtonElement;
    expect(button.textContent).toBe('Play trace');
    expect(button.disabled).toBe(false);
    fireEvent.click(button);
    const options = within(screen.getByTestId('trace-popover')).getAllByTestId('trace-option');
    expect(options.map((o) => o.textContent)).toEqual(DEMOS.map((d) => d.name + d.description));
    expect(options[0].firstElementChild!.className).toContain('font-mono');

    fireEvent.click(options[1]);
    await waitFor(() => expect(useUser.getState().chatId).toBe('chat7'));
    expect(api.playDemo).toHaveBeenCalledWith(TRACE);
    expect(sockets).toEqual(['c1', 'chat7']);
    expect(api.deleteChat).toHaveBeenCalledWith('c1');
    expect(sessionStorage.getItem('chorus.user.chat')).toBe('chat7');
    expect(screen.queryByTestId('trace-popover')).toBeNull();
    // The Activity panel opens with the trace.
    expect(screen.getByTestId('activity-panel')).toBeTruthy();
    expect(screen.getByTestId('trace-name').textContent).toBe(TRACE);
  });

  it('is disabled with a tooltip when live mode is unavailable, and shows a refused play as an error', async () => {
    const { api, ApiError } = await import('../api');
    live = false;
    await mount();
    const button = screen.getByTestId('trace-button') as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.title).toContain('live mode');
    fireEvent.click(button);
    expect(screen.queryByTestId('trace-popover')).toBeNull();

    vi.mocked(api.playDemo).mockRejectedValueOnce(new ApiError('live mode is unavailable', 409));
    await act(() => useUser.getState().playDemo(TRACE));
    expect(screen.getByTestId('user-banner-error').textContent).toContain('live mode is unavailable');
    expect(useUser.getState().chatId).toBe('c1');
    expect(useUser.getState().trace).toBeNull();
    expect(screen.queryByTestId('trace-banner')).toBeNull();
  });

  it('locks both composers and the co-workers, and shows progress from demo frames', async () => {
    const { api } = await import('../api');
    await mount();
    fireEvent.change(input('user-composer-input'), { target: { value: 'half a thought' } });
    await play();

    // Locked from the moment the view switches, before any event arrives.
    const box = input('user-composer-input');
    expect([box.disabled, box.value, box.placeholder]).toEqual([true, '', LOCKED]);
    expect((screen.getByTestId('user-composer-send') as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByTestId('user-mention-button') as HTMLButtonElement).disabled).toBe(true);
    expect(screen.queryByTestId('user-suggestion')).toBeNull();
    expect((screen.getByTestId('coworkers-button') as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByTestId('trace-status').textContent).toBe('Playing');
    // No co-workers in a trace chat: only User and Chorus until the cast speaks.
    expect(screen.getAllByTestId('user-member')).toHaveLength(2);

    feed([runStarted(), logged(1, 'Trader 1', '@Chorus price of BTC?'), ev('request_created', { request: request('q1', 1, 'Trader 1') }, 'router'), logged(2, 'Trader 10', 'morning'), logged(3, 'Erin', 'hi all')]);
    expect(useUser.getState().state.run?.scenario).toBe(TRACE);
    frame({ type: 'demo', name: TRACE, status: 'playing', step: 3, steps: 7 });
    expect(screen.getByTestId('trace-status').textContent).toBe('Playing · 3 of 7 messages sent');
    expect(screen.getByTestId('trace-banner').getAttribute('data-status')).toBe('playing');
    expect(screen.getAllByTestId('user-member').map((m) => m.getAttribute('data-name'))).toEqual(['User', 'Chorus', 'Trader 1', 'Trader 10', 'Erin']);
    expect(screen.getByTestId('user-member-count').textContent).toContain('5 members');
    expect(screen.getAllByTestId('user-msg')).toHaveLength(3);

    // Threads still open; the thread composer is locked too.
    act(() => useUser.getState().openThread(1));
    const reply = input('user-thread-composer-input');
    expect([reply.disabled, reply.placeholder]).toEqual([true, LOCKED]);
    expect((screen.getByTestId('user-thread-broadcast') as HTMLInputElement).disabled).toBe(true);
    expect((screen.getByTestId('user-thread-composer-send') as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(reply, { target: { value: 'let me in' } });
    fireEvent.keyDown(reply, { key: 'Enter' });
    await act(() => useUser.getState().send('let me in', { replyTo: 1, broadcast: true }));
    await act(() => useUser.getState().send('let me in'));
    expect(api.postMessage).not.toHaveBeenCalled();

    frame({ type: 'demo', name: TRACE, status: 'playing', step: 7, steps: 7 });
    expect(screen.getByTestId('trace-status').textContent).toBe('All 7 messages sent · waiting for Chorus');
    frame({ type: 'demo', name: TRACE, status: 'finished', step: 7, steps: 7 });
    expect(screen.getByTestId('trace-status').textContent).toBe('All 7 messages sent · waiting for Chorus');
    feed([ev('request_cancelled', { request: { ...request('q1', 1, 'Trader 1', true), status: 'cancelled' }, by: 'Trader 1' }, 'router')]);
    expect(useUser.getState().state.requests.q1.settled).toBe(true);
    expect(screen.getByTestId('trace-status').textContent).toBe('Finished');
    expect(screen.getByTestId('trace-banner').getAttribute('data-status')).toBe('finished');
    // Still locked once finished.
    expect(input('user-composer-input').disabled).toBe(true);
  });

  it('a reattached trace chat locks from its run_started event', async () => {
    sessionStorage.setItem('chorus.user.chat', 'chat7');
    render(<UserApp />);
    await waitFor(() => expect(useUser.getState().chatId).toBe('chat7'));
    expect(input('user-composer-input').disabled).toBe(false);
    feed([runStarted()]);
    expect(input('user-composer-input').disabled).toBe(true);
    expect(screen.getByTestId('trace-name').textContent).toBe(TRACE);
  });

  it('Exit trace starts a normal chat again', async () => {
    const { api } = await import('../api');
    await mount();
    await play();
    feed([runStarted(), logged(1, 'Trader 1', 'hello')]);
    frame({ type: 'demo', name: TRACE, status: 'playing', step: 1, steps: 7 });
    vi.mocked(api.deleteChat).mockClear();
    fireEvent.click(screen.getByTestId('trace-exit'));
    await waitFor(() => expect(useUser.getState().chatId).toBe('c2'));
    expect(api.deleteChat).toHaveBeenCalledWith('chat7');
    expect(api.createUserChat).toHaveBeenLastCalledWith('live', 'low');
    expect(useUser.getState().trace).toBeNull();
    expect(useUser.getState().demo).toBeNull();
    expect(screen.queryByTestId('trace-banner')).toBeNull();
    expect(screen.queryAllByTestId('user-msg')).toHaveLength(0);
    const box = input('user-composer-input');
    expect([box.disabled, box.value, box.placeholder]).toEqual([false, '', 'Message #trading-desk']);
    expect((screen.getByTestId('coworkers-button') as HTMLButtonElement).disabled).toBe(false);
    expect(screen.getAllByTestId('user-suggestion').length).toBeGreaterThan(0);
    expect(screen.getAllByTestId('user-member')).toHaveLength(6);
    fireEvent.change(box, { target: { value: 'hello again' } });
    fireEvent.keyDown(box, { key: 'Enter' });
    await waitFor(() => expect(api.postMessage).toHaveBeenCalledWith('c2', 'User', 'hello again', null, false));
  });
});
