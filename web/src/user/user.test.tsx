// The user view: pure logic (grouping, unread derivation, title) and a render test.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { matchMentions, MENTION_NAMES, mentionsName } from '../components/Mentions';
import { chatThreads, initialState, reduce, type UIState } from '../state/reducer';
import type { ChorusEvent, Message, Request } from '../state/types.gen';
import { attention, clock, groupRows, participants, threadUnread, titleFor, toastText, typingLine, typists, unreadOf } from './logic';
import { resetUserStore, TYPING_MS, useUser } from './store';
import UserApp from './UserApp';

const CHAT = 'c1';
const T0 = Date.parse('2026-01-05T10:42:00');
let eid = 0;

function msg(seq: number, sender: string, text: string, extra: Partial<Message> = {}): Message {
  return {
    chat_id: CHAT,
    seq,
    sender,
    is_agent: sender === 'agent',
    text,
    reply_to: null,
    mentions_agent: /@(agent|chorus)\b/i.test(text),
    request_id: null,
    version: null,
    reply_kind: null,
    t: seq,
    ...extra,
  };
}
/** A `message_logged` event `min` minutes after T0. */
function logged(m: Message, min = 0): ChorusEvent {
  return { eid: ++eid, chat_id: CHAT, t: min * 60, ts: new Date(T0 + min * 60000).toISOString(), actor: 'chat', type: 'message_logged', payload: { message: m } } as ChorusEvent;
}
function requestBy(id: string, requester: string, origin: number): ChorusEvent {
  const request = { id, label: 'R1', chat_id: CHAT, thread_id: id, origin_seq: origin, requester, turns: [], status: 'active', settled: false, version: 1 } as unknown as Request;
  return { eid: ++eid, chat_id: CHAT, t: 0, ts: new Date(T0).toISOString(), actor: 'router', type: 'request_created', payload: { request } } as ChorusEvent;
}
const fold = (events: ChorusEvent[]): UIState => events.reduce(reduce, initialState());

/** User asks, the agent answers in the thread, Bob mentions User, Alice chats twice. */
function story(): ChorusEvent[] {
  return [
    logged(msg(1, 'User', '@agent what is the BTC price?'), 0),
    requestBy('q1', 'User', 1),
    logged(msg(2, 'agent', 'BTC is at 97,120.', { request_id: 'q1', reply_to: 1, reply_kind: 'answer' }), 1),
    logged(msg(3, 'Bob', 'hey @User, did you see funding on SOL?'), 2),
    logged(msg(4, 'Alice', 'morning all'), 3),
    logged(msg(5, 'Alice', 'coffee first'), 4),
    logged(msg(6, 'Alice', 'back now'), 20),
  ];
}

beforeEach(() => {
  eid = 0;
});

describe('mention names', () => {
  it('knows User, and a view can list only the names it wants', () => {
    expect(MENTION_NAMES).toContain('User');
    expect(mentionsName('ping @user please', 'User')).toBe(true);
    expect(mentionsName('the user said', 'User')).toBe(false);
    expect(MENTION_NAMES[0]).toBe('Chorus');
    expect(MENTION_NAMES).not.toContain('agent');
    expect(mentionsName('@agent price?', 'Chorus') && mentionsName('hey @chorus', 'Chorus')).toBe(true);
    expect(matchMentions('', ['Chorus', 'Alice', 'Bob'])).toEqual(['Chorus', 'Alice', 'Bob']);
    expect(matchMentions('u', ['Chorus', 'Alice'])).toEqual([]);
  });
});

describe('grouping', () => {
  it('collapses consecutive messages from one sender within a few minutes', () => {
    const events = story();
    const st = fold(events);
    const ts: Record<number, number> = {};
    for (const e of events) if (e.type === 'message_logged') ts[e.payload.message.seq] = Date.parse(e.ts);
    const threads = chatThreads(st);
    expect(threads.main).toEqual([1, 3, 4, 5, 6]);
    expect(threads.replies).toEqual({ 1: [2] });
    expect(threads.rootOf).toEqual({ 2: 1 });
    const rows = groupRows(st, threads, (s) => ts[s]);
    // 5 joins 4 (one minute apart); 6 is sixteen minutes later and gets its own header.
    expect(rows).toEqual([
      { seq: 1, head: true },
      { seq: 3, head: true },
      { seq: 4, head: true },
      { seq: 5, head: false },
      { seq: 6, head: true },
    ]);
  });

  it('a message with a reply thread ends its group', () => {
    const st = fold([
      logged(msg(1, 'User', '@agent price of ETH?'), 0),
      logged(msg(2, 'agent', 'ETH is at 3,410.', { reply_to: 1, reply_kind: 'answer' }), 0),
      logged(msg(3, 'User', 'thanks'), 1),
    ]);
    expect(groupRows(st, chatThreads(st), (s) => s * 1000).map((r) => r.head)).toEqual([true, true]);
  });
});

describe('attention and unread', () => {
  it('flags @User mentions and agent replies to requests User made, and nothing else', () => {
    const st = fold([
      ...story(),
      logged(msg(7, 'Carol', '@agent SOL open interest?'), 21),
      requestBy('q2', 'Carol', 7),
      logged(msg(8, 'agent', 'SOL OI is 2.1B.', { request_id: 'q2', reply_to: 7, reply_kind: 'answer' }), 22),
      logged(msg(9, 'User', 'note to self: @User'), 23),
    ]);
    const items = attention(st, chatThreads(st));
    expect(items).toEqual([
      { seq: 2, kind: 'reply', host: 1 },
      { seq: 3, kind: 'mention', host: null },
    ]);
    expect(threadUnread(unreadOf(items, {}))).toEqual({ 1: 1 });
    expect(unreadOf(items, { 2: true })).toEqual([{ seq: 3, kind: 'mention', host: null }]);
    expect(threadUnread(unreadOf(items, { 2: true }))).toEqual({});
  });

  it("flags other people's replies in a thread User started, wherever Chorus's answer was asked for", () => {
    const st = fold([
      logged(msg(1, 'User', 'who is covering the close?'), 0),
      logged(msg(2, 'Alice', 'me'), 1), // top-level chatter: not flagged
      logged(msg(3, 'Bob', 'i can', { reply_to: 1 }), 2),
      logged(msg(4, 'User', 'thanks', { reply_to: 3 }), 3), // own message
      logged(msg(5, 'Carol', '@agent ETH price?', { reply_to: 1 }), 4),
      requestBy('q5', 'Carol', 5),
      logged(msg(6, 'agent', 'ETH is 3,410.', { request_id: 'q5', reply_to: 5, reply_kind: 'answer' }), 5),
      logged(msg(7, 'Dave', 'unrelated', { reply_to: 2 }), 6), // Alice's thread
      logged(msg(8, 'Dave', 'for the channel too', { reply_to: 1, broadcast: true }), 7),
    ]);
    const threads = chatThreads(st);
    expect(threads.main).toEqual([1, 2, 8]);
    expect(threads.replies).toEqual({ 1: [3, 4, 5, 6, 8], 2: [7] });
    const items = attention(st, threads);
    // 6 answers Carol's request, so it is hers to be told about, not User's
    expect(items).toEqual([
      { seq: 3, kind: 'reply', host: 1 },
      { seq: 5, kind: 'reply', host: 1 },
      { seq: 8, kind: 'reply', host: 1 },
    ]);
    expect(threadUnread(unreadOf(items, { 3: true }))).toEqual({ 1: 2 });
    expect(participants(st, threads.replies[1])).toEqual([
      { name: 'Bob', isAgent: false },
      { name: 'User', isAgent: false },
      { name: 'Carol', isAgent: false },
    ]);
    expect(participants(st, [6, 6, 3])).toEqual([{ name: 'Chorus', isAgent: true }, { name: 'Bob', isAgent: false }]);
    // a broadcast row never tucks under the row above, and nothing tucks under it
    expect(groupRows(st, threads, (q) => q * 1000).map((r) => r.head)).toEqual([true, true, true]);
  });

  it('does not flag a cancel acknowledgement', () => {
    const st = fold([
      logged(msg(1, 'User', '@agent price of ETH?'), 0),
      logged(msg(2, 'agent', 'Cancelled.', { reply_to: 1, reply_kind: 'cancel_ack' }), 0),
    ]);
    expect(attention(st, chatThreads(st))).toEqual([]);
  });

  it('words the title, toast and typing line', () => {
    expect(titleFor(2, true)).toBe('(2) Chorus');
    expect(titleFor(2, false)).toBe('Chorus');
    expect(titleFor(0, true)).toBe('Chorus');
    expect(clock(T0)).toBe('10:42 AM');
    expect(toastText(msg(3, 'Bob', 'hey @User\nsecond line'), 'mention')).toEqual({ title: 'Bob mentioned you', body: 'hey @User' });
    expect(toastText(msg(2, 'agent', 'BTC is at 97,120.'), 'reply').title).toBe('Chorus replied to you');
    expect(toastText(msg(2, 'agent', 'hi @User'), 'mention').title).toBe('Chorus mentioned you');
  });

  it('words the typing line like Slack', () => {
    expect(typingLine([])).toBe('');
    expect(typingLine(['Alice'])).toBe('Alice is typing…');
    expect(typingLine(['Chorus'])).toBe('Chorus is typing…');
    expect(typingLine(['Alice', 'Bob'])).toBe('Alice and Bob are typing…');
    expect(typingLine(['Alice', 'Bob', 'Chorus'])).toBe('Alice, Bob and Chorus are typing…');
    expect(typingLine(['Alice', 'Bob', 'Carol', 'Chorus'])).toBe('Several people are typing…');
    expect(typingLine(['Alice', 'Bob', 'Carol', 'Dave', 'Chorus'])).toBe('Several people are typing…');
    // co-workers in the order they started, the assistant last
    expect(typists({ Bob: 1, Alice: 2 }, true)).toEqual(['Bob', 'Alice', 'Chorus']);
    expect(typists({ Bob: 1 }, false)).toEqual(['Bob']);
    expect(typists({}, true)).toEqual(['Chorus']);
  });
});

describe('typing frames', () => {
  beforeEach(() => {
    resetUserStore(CHAT);
    eid = 0;
  });
  const frame = (f: Record<string, unknown>) => useUser.getState().frame(f);
  const who = () => Object.keys(useUser.getState().typing);

  it('starts on on:true (or no `on`), stops on on:false, and keeps the starting order', () => {
    frame({ type: 'typing', sender: 'Bob', on: true });
    frame({ type: 'typing', sender: 'Alice' }); // an older server: no `on` means on
    expect(who()).toEqual(['Bob', 'Alice']);
    frame({ type: 'typing', sender: 'Bob', on: true }); // repeated: no reordering
    expect(who()).toEqual(['Bob', 'Alice']);
    frame({ type: 'typing', sender: 'Bob', on: false });
    expect(who()).toEqual(['Alice']);
    frame({ type: 'typing', sender: 'Bob', on: false }); // not typing: nothing happens
    frame({ type: 'typing', sender: 'User', on: true }); // never yourself
    frame({ type: 'ping' });
    frame({ type: 'typing', sender: 7, on: true });
    expect(who()).toEqual(['Alice']);
    frame({ type: 'typing', sender: 'Bob', on: true }); // started again: now after Alice
    expect(who()).toEqual(['Alice', 'Bob']);
  });

  it("clears a sender when their message arrives, and nobody else's", () => {
    frame({ type: 'typing', sender: 'Alice', on: true });
    frame({ type: 'typing', sender: 'Bob', on: true });
    useUser.getState().ingest([logged(msg(1, 'User', 'Alice please look into BTC funding'), 0)]);
    expect(who()).toEqual(['Alice', 'Bob']);
    useUser.getState().ingest([logged(msg(2, 'Alice', 'on it'), 1)]);
    expect(who()).toEqual(['Bob']);
  });

  it('expires after 60 s when the off frame is lost', () => {
    vi.useFakeTimers();
    try {
      expect(TYPING_MS).toBe(60_000);
      frame({ type: 'typing', sender: 'Alice', on: true });
      vi.advanceTimersByTime(40_000);
      frame({ type: 'typing', sender: 'Bob', on: true });
      vi.advanceTimersByTime(19_000);
      expect(who()).toEqual(['Alice', 'Bob']); // far longer than a pre-post pause
      vi.advanceTimersByTime(1_100);
      expect(who()).toEqual(['Bob']);
      vi.advanceTimersByTime(40_000);
      expect(who()).toEqual([]);
    } finally {
      vi.useRealTimers();
    }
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
      config: vi.fn(async () => ({ live_available: false, coworkers_available: true, router_model: '', agent_model: '', defaults: {} })),
      createUserChat: vi.fn(async () => ({ chat_id: 'c1' })),
      postMessage: vi.fn(async () => ({ seq: 1, eid: 1 })),
      setCoworkers: vi.fn(async (_id: string, activity: string) => ({ activity, names: ['Alice', 'Bob', 'Carol', 'Dave'], available: true })),
      deleteChat: vi.fn(async () => undefined),
    },
  };
});

describe('user view', () => {
  beforeEach(() => {
    sessionStorage.clear();
    resetUserStore();
  });

  const mount = async () => {
    render(<UserApp />);
    await waitFor(() => expect(useUser.getState().chatId).toBe('c1'));
  };

  it('shows only the chat, with the intro, the banner and the co-workers at the default level', async () => {
    await mount();
    expect(screen.getByTestId('user-intro').textContent).toContain('This is the very beginning of #trading-desk');
    expect(screen.getByTestId('user-banner-mock').textContent).toBe('Running in mock mode: scripted replies');
    expect(screen.getByPlaceholderText('Message #trading-desk')).toBeTruthy();
    expect(screen.getAllByTestId('user-member').map((m) => m.getAttribute('data-name'))).toEqual(['User', 'Chorus', 'Alice', 'Bob', 'Carol', 'Dave']);
    expect(screen.getByTestId('user-member-count').textContent).toContain('6 members');
    // The internals are one click away in the Activity panel, not a navigation.
    expect(screen.queryByTestId('system-view-link')).toBeNull();
    expect(screen.getByTestId('activity-button').getAttribute('aria-pressed')).toBe('false');
    for (const id of ['system-column', 'timeline', 'drawer', 'transport', 'chat-panel']) expect(screen.queryByTestId(id)).toBeNull();
  });

  it("keeps Chorus's reply out of the channel, behind a reply bar with an unread cue, and highlights a mention of @User", async () => {
    await mount();
    act(() => useUser.getState().ingest(story()));

    const rows = screen.getAllByTestId('user-msg');
    expect(rows.map((r) => r.getAttribute('data-seq'))).toEqual(['1', '3', '4', '5', '6']);
    expect(rows[0].getAttribute('data-sender')).toBe('User');
    expect(within(rows[0]).getByTestId('user-msg-time').textContent).toBe('10:42 AM');
    // Alice's second message tucks under her first: no header of its own.
    expect(rows[3].getAttribute('data-head')).toBeNull();
    expect(within(rows[3]).queryByTestId('user-msg-time')).toBeNull();

    // The answer is in the thread only: the root shows Slack's reply bar, bold with a dot while unread.
    const bar = screen.getByTestId('user-thread-toggle');
    expect(bar.getAttribute('data-unread')).toBe('1');
    expect(bar.textContent).toContain('1 reply');
    expect(bar.textContent).toContain('Last reply 10:43 AM');
    expect(bar.textContent).toContain('View thread');
    expect([...within(bar).getByTestId('user-thread-avatars').children].map((c) => c.getAttribute('data-name'))).toEqual(['Chorus']);
    expect(within(bar).getByTestId('user-unread-dot')).toBeTruthy();
    expect(screen.queryByTestId('user-thread-pane')).toBeNull();

    // Bob's message mentions @User: yellow highlight, mention drawn as a chip.
    expect(rows[1].getAttribute('data-highlight')).toBe('true');
    expect(rows[1].className).toContain('u-highlight');
    expect(within(rows[1]).getByTestId('mention').textContent).toBe('@User');
    expect(rows[2].getAttribute('data-highlight')).toBeNull();

    // The bar opens the thread pane: header, the root, a divider, then the reply as "Chorus" with the APP badge.
    fireEvent.click(bar);
    const pane = screen.getByTestId('user-thread-pane');
    expect(pane.textContent).toContain('Thread# trading-desk');
    expect(within(pane).getByTestId('user-thread-count').textContent).toBe('1 reply');
    const [root, reply] = within(pane).getAllByTestId('user-msg');
    expect(root.getAttribute('data-seq')).toBe('1');
    expect(reply.getAttribute('data-sender')).toBe('Chorus');
    expect(reply.textContent).toContain('APP');
    expect(reply.textContent).toContain('BTC is at 97,120.');
    expect(reply.textContent).not.toContain('R1');
    expect(reply.getAttribute('data-highlight')).toBe('true');
    expect(within(pane).getByPlaceholderText('Reply…')).toBeTruthy();
    expect(screen.getByTestId('user-sidebar')).toBeTruthy();

    // Once read, the cues go.
    act(() => useUser.getState().markRead([2, 3]));
    expect(screen.getByTestId('user-thread-toggle').getAttribute('data-unread')).toBeNull();
    expect(screen.queryByTestId('user-unread-dot')).toBeNull();
    expect(screen.queryAllByTestId('user-msg').some((r) => r.getAttribute('data-highlight'))).toBe(false);

    // Escape closes the pane; so does the X.
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByTestId('user-thread-pane')).toBeNull();
    fireEvent.click(screen.getByTestId('user-thread-toggle'));
    fireEvent.click(screen.getByTestId('user-thread-close'));
    expect(screen.queryByTestId('user-thread-pane')).toBeNull();
  });

  it('replies from the thread pane (optionally also to the channel); the channel box posts top-level', async () => {
    const { api } = await import('../api');
    vi.mocked(api.postMessage).mockClear();
    await mount();
    act(() => useUser.getState().ingest(story()));
    // "Reply in thread" on Bob's message opens a thread rooted at it.
    fireEvent.click(within(screen.getAllByTestId('user-msg')[1]).getByTestId('user-reply-action'));
    const pane = screen.getByTestId('user-thread-pane');
    expect(pane.getAttribute('data-thread')).toBe('3');
    expect(within(pane).queryByTestId('user-thread-count')).toBeNull();
    expect(screen.queryByTestId('user-reply-chip')).toBeNull();

    const input = screen.getByTestId('user-thread-composer-input') as HTMLTextAreaElement;
    fireEvent.change(input, { target: { value: '@', selectionStart: 1 } });
    expect(screen.getAllByTestId('mention-option').map((o) => o.getAttribute('data-name'))).toEqual(['Chorus', 'Alice', 'Bob', 'Carol', 'Dave']);
    // Escape closes the mention menu, not the pane.
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(screen.queryByTestId('mention-option')).toBeNull();
    expect(screen.getByTestId('user-thread-pane')).toBeTruthy();
    fireEvent.change(input, { target: { value: '@ch', selectionStart: 3 } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(input.value).toBe('@Chorus ');

    fireEvent.change(input, { target: { value: '@Chorus on it', selectionStart: 13 } });
    fireEvent.keyDown(input, { key: 'Enter', shiftKey: true });
    expect(api.postMessage).not.toHaveBeenCalled();
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(api.postMessage).toHaveBeenLastCalledWith('c1', 'User', '@Chorus on it', 3, false));
    expect(input.value).toBe('');

    // "Also send to # trading-desk" is off by default and resets after each send.
    const also = screen.getByTestId('user-thread-broadcast') as HTMLInputElement;
    expect(also.checked).toBe(false);
    expect(also.closest('label')!.textContent).toBe('Also send to # trading-desk');
    fireEvent.click(also);
    fireEvent.change(input, { target: { value: 'everyone should see this', selectionStart: 5 } });
    fireEvent.click(screen.getByTestId('user-thread-composer-send'));
    await waitFor(() => expect(api.postMessage).toHaveBeenLastCalledWith('c1', 'User', 'everyone should see this', 3, true));
    expect(also.checked).toBe(false);

    // The channel's own box always posts a top-level message, pane open or not.
    const main = screen.getByTestId('user-composer-input') as HTMLTextAreaElement;
    fireEvent.change(main, { target: { value: 'hello channel', selectionStart: 5 } });
    fireEvent.keyDown(main, { key: 'Enter' });
    await waitFor(() => expect(api.postMessage).toHaveBeenLastCalledWith('c1', 'User', 'hello channel', null, false));
  });

  it("shows people's thread replies only in the thread, and a broadcast reply in both with its line", async () => {
    await mount();
    act(() =>
      useUser.getState().ingest([
        ...story(),
        logged(msg(7, 'Bob', 'higher than i thought', { reply_to: 2 }), 21),
        logged(msg(8, 'Carol', 'desk-wide: BTC is through 97k', { reply_to: 1, broadcast: true }), 22),
      ]),
    );
    const list = screen.getByTestId('user-messages');
    expect(within(list).getAllByTestId('user-msg').map((r) => r.getAttribute('data-seq'))).toEqual(['1', '3', '4', '5', '6', '8']);
    const bar = screen.getByTestId('user-thread-toggle');
    expect(bar.textContent).toContain('3 replies');
    expect(bar.getAttribute('data-unread')).toBe('3');
    expect([...within(bar).getByTestId('user-thread-avatars').children].map((c) => c.getAttribute('data-name'))).toEqual(['Chorus', 'Bob', 'Carol']);

    // The broadcast copy in the channel names its thread; clicking the line opens the pane.
    const line = within(list).getByTestId('user-broadcast-line');
    expect(line.closest('[data-seq]')!.getAttribute('data-seq')).toBe('8');
    expect(line.textContent).toBe('replied to a thread:@agent what is the BTC price?');
    fireEvent.click(line);
    const pane = screen.getByTestId('user-thread-pane');
    expect(within(pane).getAllByTestId('user-msg').map((r) => r.getAttribute('data-seq'))).toEqual(['1', '2', '7', '8']);
    expect(within(pane).getByTestId('user-thread-count').textContent).toBe('3 replies');
    expect(within(pane).queryByTestId('user-broadcast-line')).toBeNull();
    expect(within(pane).queryByTestId('user-reply-action')).toBeNull();
  });

  it('a toast click opens the thread pane on the message', async () => {
    await mount();
    act(() => useUser.getState().ingest(story()));
    act(() => useUser.getState().pushToast({ seq: 2, host: 1, sender: 'agent', isAgent: true, title: 'Chorus replied to you', body: 'BTC is at 97,120.' }));
    fireEvent.click(screen.getByTestId('user-toast'));
    expect(screen.getByTestId('user-thread-pane').getAttribute('data-thread')).toBe('1');
    expect(useUser.getState().jump).toMatchObject({ seq: 2, host: 1 });
    expect(screen.queryByTestId('user-toast')).toBeNull();
  });

  it('shows who is typing: Chorus from request_created until the request ends, co-workers by frame', async () => {
    await mount();
    const line = () => screen.getByTestId('user-typing');
    expect(line().textContent).toBe('');
    expect(screen.queryByTestId('user-typing-dots')).toBeNull();
    act(() => useUser.getState().ingest([logged(msg(1, 'User', '@Chorus what is the BTC price?'), 0)]));
    expect(line().textContent).toBe(''); // logged, not yet picked up by the router
    const created = requestBy('q1', 'User', 1);
    act(() => useUser.getState().ingest([created]));
    expect(line().textContent).toBe('Chorus is typing…');
    expect(screen.getByTestId('user-typing-dots').children).toHaveLength(3);
    act(() => useUser.getState().frame({ type: 'typing', sender: 'Alice', on: true }));
    expect(line().textContent).toBe('Alice and Chorus are typing…');
    act(() => useUser.getState().frame({ type: 'typing', sender: 'Bob', on: true }));
    expect(line().textContent).toBe('Alice, Bob and Chorus are typing…');
    act(() => useUser.getState().frame({ type: 'typing', sender: 'Alice', on: false }));
    act(() => useUser.getState().frame({ type: 'typing', sender: 'Bob', on: false }));
    const request = { ...(created.payload as { request: Request }).request, status: 'cancelled', settled: true };
    const cancelled = { ...created, eid: ++eid, type: 'request_cancelled', payload: { request, by: 'User' } } as unknown as ChorusEvent;
    act(() => useUser.getState().ingest([cancelled]));
    expect(line().textContent).toBe('');
    expect(screen.queryByTestId('user-typing-dots')).toBeNull();
  });

  it('switches co-workers off and resets after an inline confirmation', async () => {
    const { api } = await import('../api');
    await mount();
    fireEvent.click(screen.getByTestId('coworkers-button'));
    const pop = screen.getByTestId('coworkers-popover');
    expect(within(pop).getAllByRole('radio').map((r) => r.textContent)).toEqual([
      'OffJust you and Chorus.',
      'LowOnly speak when you @ them.',
      'HighA busy desk, chatting and working on their own things.',
    ]);
    fireEvent.click(screen.getByTestId('coworkers-off'));
    await waitFor(() => expect(screen.getAllByTestId('user-member')).toHaveLength(2));
    expect(api.setCoworkers).toHaveBeenCalledWith('c1', 'off');

    act(() => useUser.getState().ingest(story()));
    fireEvent.click(screen.getByTestId('reset-button'));
    expect(api.deleteChat).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('reset-yes'));
    await waitFor(() => expect(api.deleteChat).toHaveBeenCalledWith('c1'));
    await waitFor(() => expect(screen.queryAllByTestId('user-msg')).toHaveLength(0));
    expect(api.createUserChat).toHaveBeenLastCalledWith('mock', 'off');
  });
});
