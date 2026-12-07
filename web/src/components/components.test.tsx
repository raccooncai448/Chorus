// Render tests (SPEC 9.9): the stale banner, the correction badge, the timeline marks.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import App from '../App';
import type { TraceFile } from '../api';
import fixtureJson from '../fixtures/worked_example.fixture.json';
import { useStore } from '../state/store';
import BoardTable from './BoardTable';
import ChatPanel from './ChatPanel';
import EventFeed from './EventFeed';
import StageStrip from './StageStrip';
import Timeline from './Timeline';
import Transport from './Transport';

const fixture = fixtureJson as unknown as TraceFile;
const events = fixture.events;
const staleIndex = events.findIndex((e) => e.type === 'gate_verdict' && e.payload.verdict === 'stale') + 1;
const seek = (i: number) => act(() => useStore.getState().seekIndex(i));
const seekPos = (pos: number) => act(() => useStore.getState().seekPos(pos));

beforeEach(() => {
  act(() => useStore.getState().loadTraceData(fixture));
});

describe('stage strip', () => {
  it('shows the red stale banner from the refusal until that request is next replied to', () => {
    render(<StageStrip />);
    seek(staleIndex - 1);
    expect(screen.queryByTestId('stale-banner')).toBeNull();

    seek(staleIndex);
    const banner = screen.getByTestId('stale-banner');
    expect(banner.textContent).toContain('Refused a stale answer to R1: stamp 5, version 8');
    expect(banner.className).toContain('bg-red-600');

    // it stays while the agent redoes the work...
    seekPos(19.0);
    expect(screen.getByTestId('stale-banner')).toBeTruthy();
    // ...and goes when R1's answer is posted
    seekPos(19.1);
    expect(screen.queryByTestId('stale-banner')).toBeNull();
  });

  it('captions the current event and lights its stage', () => {
    render(<StageStrip />);
    seek(events.findIndex((e) => e.type === 'message_classified' && e.payload.kind === 'CHATTER') + 1);
    expect(screen.getByTestId('stage-caption').textContent).toBe('Chatter, ignored');
    expect(screen.getByTestId('stage-router').getAttribute('data-active')).toBe('true');

    seek(events.findIndex((e) => e.type === 'request_amended' && e.payload.request.version === 8) + 1);
    expect(screen.getByTestId('stage-caption').textContent).toBe('Amends R1 to version 8');

    seek(events.findIndex((e) => e.type === 'agent_folded' && e.payload.from_version === 1) + 1);
    expect(screen.getByTestId('stage-caption').textContent).toContain('A1 folded the update into R1');
    expect(screen.getByTestId('stage-agents').getAttribute('data-active')).toBe('true');

    seek(events.findIndex((e) => e.type === 'reply_posted') + 1);
    expect(screen.getByTestId('stage-caption').textContent).toContain('Posted answer to R2');
    expect(screen.getByTestId('stage-sequencer').getAttribute('data-active')).toBe('true');
  });
});

describe('chat panel', () => {
  it('keeps every reply out of the main chat, in collapsed threads under the root message', () => {
    render(<ChatPanel />);
    seek(events.length);
    // six top-level messages; Carol's reply (8) is inside message 1's thread
    expect(screen.getAllByTestId('msg-human').map((el) => el.getAttribute('data-seq'))).toEqual(['1', '2', '3', '5', '6', '10']);
    expect(screen.queryAllByTestId('msg-agent')).toHaveLength(0);
    expect(screen.queryAllByTestId('thread')).toHaveLength(0);

    const toggles = screen.getAllByTestId('thread-toggle');
    expect(toggles.map((el) => [Number(el.closest('[data-testid="msg-human"]')!.getAttribute('data-seq')), el.getAttribute('data-count')])).toEqual([
      [1, '3'],
      [2, '1'],
      [6, '1'],
    ]);
    expect(toggles[0].textContent).toContain('3 replies');
    expect(toggles[0].textContent).toContain('29.9 s');
    expect(toggles[1].textContent).toContain('1 reply');
    expect(toggles[1].getAttribute('aria-expanded')).toBe('false');

    // one thread opens and closes on its own
    fireEvent.click(toggles[0]);
    const thread = screen.getByTestId('thread');
    expect([...thread.children].map((el) => [el.getAttribute('data-testid'), el.getAttribute('data-seq')])).toEqual([
      ['msg-human', '8'],
      ['msg-agent', '9'],
      ['msg-agent', '11'],
    ]);
    expect(screen.getAllByTestId('msg-agent')).toHaveLength(2);
    expect(screen.getAllByTestId('msg-human')).toHaveLength(7);
    expect(useStore.getState().selected).toBeNull(); // the toggle does not select the request
    fireEvent.click(screen.getAllByTestId('thread-toggle')[0]);
    expect(screen.queryAllByTestId('msg-agent')).toHaveLength(0);
  });

  it('updates a collapsed thread counter as replies arrive', () => {
    render(<ChatPanel />);
    seekPos(19.1);
    const r1 = () => screen.getAllByTestId('thread-toggle').find((el) => el.closest('[data-seq="1"]'))!;
    expect(r1().getAttribute('data-count')).toBe('2');
    expect(r1().querySelector('.thread-bump')).toBeNull();
    seek(events.length);
    expect(r1().getAttribute('data-count')).toBe('3');
    expect(r1().querySelector('.thread-bump')).not.toBeNull();
    expect(screen.queryAllByTestId('msg-agent')).toHaveLength(0);
  });

  it('expand all shows every reply with tags, quotes and one correction badge', () => {
    render(<ChatPanel />);
    seek(events.length);
    fireEvent.click(screen.getByTestId('threads-toggle-all'));
    expect(screen.getAllByTestId('msg-human')).toHaveLength(7);
    const agent = screen.getAllByTestId('msg-agent');
    expect(agent).toHaveLength(4);
    // DOM order is thread by thread: R1's two replies sit under message 1
    expect(agent.map((el) => within(el).getByTestId('msg-tag').textContent)).toEqual(['R1v8', 'R1v10', 'R2v2', 'R3v6']);
    for (const el of agent) expect(el.closest('[data-testid="thread"]')).not.toBeNull();

    const badges = screen.getAllByTestId('correction-badge');
    expect(badges).toHaveLength(1);
    const correction = agent[1];
    expect(correction.contains(badges[0])).toBe(true);
    expect(correction.getAttribute('data-kind')).toBe('correction');
    // a correction quotes the answer it replaces
    expect(correction.textContent).toContain('R1@8:');

    // Carol's reply-to amendment sits in the thread of Alice's message, which is right above: no quote
    const carol = screen.getAllByTestId('msg-human').find((el) => el.getAttribute('data-seq') === '8')!;
    expect(carol.closest('[data-testid="thread"]')!.getAttribute('data-host')).toBe('1');
    expect(carol.textContent).not.toContain('summarize');
    expect(screen.queryByTestId('broadcast-line')).toBeNull();

    fireEvent.click(screen.getByTestId('threads-toggle-all'));
    expect(screen.queryAllByTestId('msg-agent')).toHaveLength(0);
  });

  it('is empty at the start and has no composer in replay', () => {
    render(<ChatPanel />);
    expect(screen.getByTestId('chat-empty')).toBeTruthy();
    expect(screen.queryByTestId('msg-human')).toBeNull();
    expect(screen.queryByTestId('composer-input')).toBeNull();
    expect(screen.getByTestId('mode-badge').textContent).toContain('REPLAY');
  });

  it('selecting a message highlights its request everywhere', () => {
    render(
      <>
        <ChatPanel />
        <Timeline />
        <BoardTable />
      </>,
    );
    seek(events.length);
    fireEvent.click(screen.getByTestId('threads-toggle-all'));
    fireEvent.click(screen.getAllByTestId('msg-agent')[0]); // R1's answer
    expect(useStore.getState().selected).toBe('fx:1');
    const selectedSeqs = [...screen.getAllByTestId('msg-human'), ...screen.getAllByTestId('msg-agent')]
      .filter((el) => el.getAttribute('data-selected'))
      .map((el) => Number(el.getAttribute('data-seq')))
      .sort((a, b) => a - b);
    expect(selectedSeqs).toEqual([1, 5, 8, 9, 10, 11]);
    expect(screen.getByTestId('timeline-row-R1').getAttribute('data-selected')).toBe('true');
    expect(screen.getByTestId('board-row-R1').getAttribute('data-selected')).toBe('true');
    expect(screen.getByTestId('board-row-R2').getAttribute('data-selected')).toBeNull();
  });
});

describe('timeline', () => {
  const count = (row: HTMLElement, id: string) => within(row).queryAllByTestId(id).length;

  it('draws every mark of the finished run on the right row', () => {
    render(<Timeline />);
    seek(events.length);
    const r1 = screen.getByTestId('timeline-row-R1');
    expect(count(r1, 'mark-amend')).toBe(3);
    expect(count(r1, 'mark-fold')).toBe(3);
    expect(count(r1, 'mark-stale')).toBe(1);
    expect(count(r1, 'mark-answer')).toBe(1);
    expect(count(r1, 'mark-correction')).toBe(1);
    expect(count(r1, 'bar-working')).toBe(2);

    for (const label of ['R2', 'R3']) {
      const row = screen.getByTestId(`timeline-row-${label}`);
      expect(count(row, 'mark-answer')).toBe(1);
      expect(count(row, 'mark-stale') + count(row, 'mark-correction') + count(row, 'mark-amend')).toBe(0);
    }
    expect(screen.getAllByTestId('mark-stale')).toHaveLength(1);
    expect(screen.getByTestId('playhead')).toBeTruthy();
  });

  it('adds marks as the replay reaches them', () => {
    render(<Timeline />);
    expect(screen.getAllByTestId('timeline-placeholder')).toHaveLength(3);
    seekPos(4.5);
    expect(screen.queryAllByTestId('mark-amend')).toHaveLength(1);
    expect(screen.queryAllByTestId('mark-fold')).toHaveLength(0);
    expect(screen.queryByTestId('timeline-row-R3')).toBeNull();
    seekPos(14.15);
    expect(screen.queryAllByTestId('mark-stale')).toHaveLength(0);
    seekPos(14.2);
    expect(screen.queryAllByTestId('mark-stale')).toHaveLength(1);
    expect(screen.queryAllByTestId('mark-correction')).toHaveLength(0);
  });

  it('places marks on a shared, stable time scale', () => {
    render(<Timeline />);
    seekPos(14.2);
    const staleX = () => Number(screen.getByTestId('mark-stale').querySelector('circle')!.getAttribute('cx'));
    const before = staleX();
    seek(events.length);
    expect(staleX()).toBe(before); // the scale does not shift as the replay advances
    const x = (id: string) => Number(screen.getByTestId(id).querySelector('circle')!.getAttribute('cx'));
    expect(x('mark-stale')).toBeLessThan(x('mark-correction'));
  });
});

describe('board', () => {
  it('marks R1 as owing a reply while refused, and settled at the end', () => {
    render(<BoardTable />);
    seek(staleIndex);
    const row = screen.getByTestId('board-row-R1');
    expect(within(row).getByTestId('board-version').textContent).toBe('v8');
    expect(within(row).getByTestId('board-posted').getAttribute('data-value')).toBe('');
    expect(within(row).getByTestId('owes-reply')).toBeTruthy();
    expect(within(screen.getByTestId('board-row-R2')).queryByTestId('owes-reply')).toBeNull();

    seek(events.length);
    const end = screen.getByTestId('board-row-R1');
    expect(within(end).getByTestId('board-version').getAttribute('data-value')).toBe('10');
    expect(within(end).getByTestId('board-posted').getAttribute('data-value')).toBe('10');
    expect(within(end).queryByTestId('owes-reply')).toBeNull();
  });

  it('expands a row to its turns and replies', () => {
    render(<BoardTable />);
    seek(events.length);
    fireEvent.click(screen.getByTestId('board-row-R1'));
    const detail = screen.getByTestId('board-detail-R1');
    expect(detail.textContent).toContain('include ETH too');
    expect(detail.textContent).toContain('correction');
    fireEvent.click(screen.getByTestId('board-row-R1'));
    expect(screen.queryByTestId('board-detail-R1')).toBeNull();
  });
});

describe('events tab and transport', () => {
  it('lists one line per event and seeks on click', () => {
    render(<EventFeed />);
    const lines = screen.getAllByTestId('event-line');
    expect(lines).toHaveLength(events.length);
    expect(screen.getAllByTestId('method-tag')).toHaveLength(7);
    fireEvent.click(lines[staleIndex - 1]);
    expect(useStore.getState().replay.index).toBe(staleIndex);
    expect(screen.getAllByTestId('event-line')[staleIndex - 1].getAttribute('data-current')).toBe('true');
  });

  it('shows reply ticks and one red stale tick on the scrubber', () => {
    render(<Transport />);
    expect(screen.getAllByTestId('tick-reply')).toHaveLength(4);
    expect(screen.getAllByTestId('tick-stale')).toHaveLength(1);
    fireEvent.click(screen.getByTestId('replay-step-fwd'));
    expect(useStore.getState().replay.index).toBe(1);
    fireEvent.click(screen.getByTestId('replay-step-back'));
    expect(useStore.getState().replay.index).toBe(0);
    fireEvent.change(screen.getByTestId('scrubber'), { target: { value: '29.9' } });
    expect(useStore.getState().replay.index).toBe(events.length);
  });
});

describe('app shell', () => {
  it('shows the empty states before any run', () => {
    act(() => useStore.setState({ tab: 'live' }));
    render(<App />);
    expect(screen.getByTestId('chat-empty').textContent).toContain('Pick a scenario and press Run, or type a message');
    expect(screen.getByTestId('mode-badge').textContent).toBe('MOCK');
    expect(screen.getAllByTestId('timeline-placeholder').length).toBeGreaterThan(0);
    expect(screen.getAllByTestId('board-placeholder').length).toBeGreaterThan(0);
    expect(screen.getByTestId('composer-input')).toBeTruthy();
    // live is disabled until /api/config says a key is present
    const live = within(screen.getByTestId('mode-select')).getByText(/Live/) as HTMLOptionElement;
    expect(live.disabled).toBe(true);
  });
});
