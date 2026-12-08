// Lanes: the fold (events -> segments and markers), its selectors, and the tab in the Activity panel.
import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { TraceFile } from '../../api';
import fixtureJson from '../../fixtures/worked_example.fixture.json';
import type { ChorusEvent } from '../../state/types.gen';
import ActivityPanel from '../ActivityPanel';
import { resetUserStore, useUser } from '../store';
import { anyActive, axisTicks, countsOf, extentOf, foldAllLanes, laneRequest, lanesSummary, orderedLanes, originOf, segmentAt, timeByKind, type Lane } from './fold';
import { chatNow, ingestLanes, resetLanes, useLanes } from './store';
import { parallel50, synth } from './synth';

const fixture = (fixtureJson as unknown as TraceFile).events;
const shape = (l: Lane) => l.segments.map((g) => `${g.kind}:${g.t0}-${g.t1 ?? ''}`);
const marks = (l: Lane) => l.markers.map((m) => `${m.kind}@${m.t}`);

describe('lanes fold', () => {
  it('turns phases into segments and ends on a posted marker', () => {
    const s = synth().job(1, 'Alice', { think: 1, toolSecs: 5 });
    const st = foldAllLanes(s.events);
    const l = st.lanes.A1;
    expect(shape(l)).toEqual(['queued:0-0.2', 'thinking:0.2-1.2', 'tool:1.2-6.2', 'thinking:6.2-7.2', 'gate:7.2-7.4']);
    expect(marks(l)).toEqual(['posted@7.4']);
    expect(l.requester).toBe('Alice');
    expect(l.segments[2].tool).toBe('wait_timer');
    expect(anyActive(st)).toBe(false);
    expect(laneRequest(l)).toBe('c1:1');
    expect(originOf(st)).toBe(0);
    expect(extentOf(st, 99)).toBeCloseTo(7.4);
    expect(lanesSummary(st, 99)).toBe('1 agent · 0 working · 1 done · 7.4 s');
    expect(segmentAt(l, 3, 99)?.kind).toBe('tool');
    expect(timeByKind(l, 99).map((k) => k.kind)).toEqual(['queued', 'thinking', 'tool', 'gate']);
  });

  it('starts a lane when its request arrived: the wait for an agent is drawn as queued', () => {
    const s = synth().at(0.5).msg(1, 'Alice', 'go').create('r', 'R1', 'Alice', 'go', 1);
    s.at(3).spawn('A1', 'r').start('r', 'A1').at(3.2).phase('A1', 'thinking', 'r').at(5).phase('A1', 'idle');
    // A later agent for the same thread does not reach back to the old request.
    s.at(40).retire('A1').at(50).create('r2', 'R2', 'Alice', 'more', 2, 'r').at(50.5).spawn('A2', 'r').start('r2', 'A2').at(51).phase('A2', 'thinking', 'r2').at(52).phase('A2', 'idle');
    // The request may be created well after its message: the message dates it.
    s.at(60).msg(7, 'Bob', 'hi').at(62).create('r3', 'R3', 'Bob', 'hi', 7).spawn('A3', 'r3').start('r3', 'A3').at(63).phase('A3', 'thinking', 'r3').at(64).phase('A3', 'idle');
    expect(shape(foldAllLanes(s.events).lanes.A3)).toEqual(['queued:60-63', 'thinking:63-64']);
    const st = foldAllLanes(s.events);
    expect(st.lanes.A1.t0).toBe(0.5);
    expect(shape(st.lanes.A1)).toEqual(['queued:0.5-3.2', 'thinking:3.2-5']);
    expect(st.lanes.A1.requests).toEqual(['r']);
    expect(shape(st.lanes.A2)).toEqual(['queued:50-51', 'thinking:51-52']);
  });

  it('keeps the last segment open mid-run and extends it to now', () => {
    const s = synth().job(1, 'Alice', { think: 1, toolSecs: 5 });
    const st = foldAllLanes(s.events.filter((e) => e.t <= 3));
    const l = st.lanes.A1;
    expect(shape(l)).toEqual(['queued:0-0.2', 'thinking:0.2-1.2', 'tool:1.2-']);
    expect(anyActive(st)).toBe(true);
    expect(extentOf(st, 4.5)).toBeCloseTo(4.5);
    expect(lanesSummary(st, 4.5)).toBe('1 agent · 1 working · 0 done · 4.5 s');
  });

  it('tells writing a tool and delegating from running one, and keeps sub-agent calls off the lane', () => {
    const s = synth().msg(1, 'Alice', 'go').create('r', 'R1', 'Alice', 'go', 1).spawn('A1', 'r').start('r', 'A1');
    s.at(1).phase('A1', 'tool', 'r', 'create_tool').toolStart('A1', 'r', 'create_tool');
    s.at(2).toolEnd('A1', 'r', 'create_tool').phase('A1', 'tool', 'r', 'delegate').toolStart('A1', 'r', 'delegate');
    s.at(3).toolStart('A1', 'r', 'price', { _sub: 's1' });
    s.at(4).toolEnd('A1', 'r', 'price', false);
    s.at(5).toolEnd('A1', 'r', 'delegate').phase('A1', 'idle');
    const l = foldAllLanes(s.events).lanes.A1;
    expect(shape(l)).toEqual(['queued:0-1', 'writing:1-2', 'delegate:2-5']);
    expect(l.subCalls).toBe(1);
    expect(l.markers).toEqual([]); // the sub-agent's failed call is not the worker's
  });

  it('draws several work stretches on one lane for follow-ups (fixture)', () => {
    const st = foldAllLanes(fixture);
    expect(Object.keys(st.lanes)).toEqual(['A1', 'A2']);
    const a2 = st.lanes.A2;
    expect(shape(a2)).toEqual(['tool:1-3', 'tool:5-7']);
    expect(marks(a2)).toEqual(['posted@3', 'posted@7']);
    expect(a2.requests).toEqual(['fx:2', 'fx:6']);
    expect(a2.requester).toBe('Bob');
    expect(anyActive(st)).toBe(false);
  });

  it('marks a stale draft, amendments and the correction (fixture)', () => {
    const a1 = foldAllLanes(fixture).lanes.A1;
    expect(marks(a1)).toEqual(['amended@4', 'amended@14.2', 'stale@14.2', 'posted@19.1', 'amended@25', 'posted@29.9']);
    // Idle between 19.1 and 25: the bar stops and starts again.
    expect(a1.segments.some((g) => g.t1 === 19.1)).toBe(true);
    expect(segmentAt(a1, 22, 99)).toBeNull();
    expect(a1.segments[a1.segments.length - 1]).toMatchObject({ kind: 'tool', t0: 25, t1: 29.9 });
  });

  it('marks a preempted tool', () => {
    const s = synth().msg(1, 'Alice', 'wait a minute').create('r', 'R1', 'Alice', 'wait a minute', 1).spawn('A1', 'r').start('r', 'A1');
    s.at(1).phase('A1', 'thinking', 'r');
    s.at(2).phase('A1', 'tool', 'r', 'wait').toolStart('A1', 'r', 'wait');
    s.at(10).amend('r', 'Alice');
    s.at(10.5).toolEnd('A1', 'r', 'wait', false).phase('A1', 'thinking', 'r');
    s.at(12).phase('A1', 'submitting', 'r').verdict('r', 'ok').posted('r').phase('A1', 'idle');
    const l = foldAllLanes(s.events).lanes.A1;
    expect(shape(l)).toEqual(['queued:0-1', 'thinking:1-2', 'tool:2-10.5', 'thinking:10.5-12']);
    expect(marks(l)).toEqual(['amended@10', 'stopped@10.5', 'posted@12']);
    expect(l.markers[1].note).toBe('wait');
    // The phase change may also come first.
    const s2 = synth().msg(1, 'Alice', 'x').create('r', 'R1', 'Alice', 'x', 1).spawn('A1', 'r').start('r', 'A1');
    s2.at(2).phase('A1', 'tool', 'r', 'wait').at(5).phase('A1', 'thinking', 'r').toolEnd('A1', 'r', 'wait', false);
    expect(marks(foldAllLanes(s2.events).lanes.A1)).toEqual(['stopped@5']);
  });

  it('marks a cancel without a posted marker for its acknowledgement', () => {
    const s = synth().msg(1, 'Alice', 'x').create('r', 'R1', 'Alice', 'x', 1).spawn('A1', 'r').start('r', 'A1');
    s.at(1).phase('A1', 'thinking', 'r');
    s.at(4).cancel('r', 'Alice').posted('r', 'cancel_ack').phase('A1', 'idle');
    const l = foldAllLanes(s.events).lanes.A1;
    expect(marks(l)).toEqual(['cancelled@4']);
    expect(shape(l)).toEqual(['queued:0-1', 'thinking:1-4']);
  });

  it('closes a lane when its agent retires, and starts over on another chat', () => {
    const s = synth().job(1, 'Alice');
    s.at(60).retire('A1');
    const st = foldAllLanes(s.events);
    expect(st.lanes.A1.ended).toBe('retired');
    const other = foldAllLanes(synth('c2').job(1, 'Bob').events, st);
    expect(other.chatId).toBe('c2');
    expect(other.lanes.A1.requester).toBe('Bob');
    expect(other.lanes.A1.segments[0].t0).toBe(0);
  });

  it('handles 50 agents: all start within a second, sorted by start, all end posted', () => {
    const evs = parallel50();
    const mid = foldAllLanes(evs.filter((e) => e.t <= 3));
    expect(countsOf(mid)).toMatchObject({ agents: 50, working: 50, done: 0 });
    const st = foldAllLanes(evs);
    const lanes = orderedLanes(st);
    expect(lanes.map((l) => l.id)).toEqual(Array.from({ length: 50 }, (_, i) => `A${i + 1}`));
    expect(lanes.every((l) => l.t0 < 1 && l.markers.length === 1 && l.markers[0].kind === 'posted')).toBe(true);
    expect(countsOf(st)).toEqual({ agents: 50, working: 0, done: 50, posted: 50 });
    expect(lanesSummary(st, 0)).toMatch(/^50 agents · 0 working · 50 done · \d+\.\d s$/);
  });

  it('picks a few round axis ticks', () => {
    expect(axisTicks(10)).toEqual([0, 2, 4, 6, 8, 10]);
    expect(axisTicks(36)).toEqual([0, 10, 20, 30]);
    expect(axisTicks(200)).toEqual([0, 60, 120, 180]);
  });
});

describe('lanes clock', () => {
  beforeEach(() => resetLanes());
  it('extends live events from when they arrive, and a replayed backlog from its own timestamps', () => {
    const evs = synth('c1', 1_000_000).job(1, 'Alice').events.filter((e) => e.t <= 3);
    // Replay: the last event (t=1.2) happened at wall 1_001_200; 4 s later the chat clock reads 5.2.
    ingestLanes(evs, 1_005_200);
    expect(chatNow(useLanes.getState().anchor, 1_005_200)).toBeCloseTo(5.2);
    // A live event re-anchors to its arrival.
    const next = { ...evs[evs.length - 1], eid: 999, t: 6 } as ChorusEvent;
    ingestLanes([next], 2_000_000);
    expect(chatNow(useLanes.getState().anchor, 2_000_500)).toBeCloseTo(6.5);
  });
});

describe('lanes tab', () => {
  beforeEach(() => {
    sessionStorage.clear();
    resetLanes();
    resetUserStore('c1');
    useUser.setState({ activityOpen: true, trace: null });
  });
  const feed = (evs: ChorusEvent[]) => act(() => useUser.getState().ingest(evs));

  it('shows the tab, renders lanes from fed events, and opens a request on click', () => {
    render(<ActivityPanel />);
    expect(screen.getByTestId('activity-tab-agents').getAttribute('aria-selected')).toBe('true');
    fireEvent.click(screen.getByTestId('activity-tab-lanes'));
    expect(sessionStorage.getItem('chorus.user.activityTab')).toBe('lanes');
    expect(screen.getByTestId('lanes').hasAttribute('data-empty')).toBe(true);
    expect(screen.getByTestId('activity-panel').className).toContain('760px');

    feed(parallel50());
    expect(screen.getAllByTestId('lane')).toHaveLength(50);
    expect(screen.getByTestId('lanes-summary').textContent).toMatch(/^50 agents · 0 working · 50 done/);
    expect(screen.getAllByTestId('lane-mark').filter((m) => m.dataset.kind === 'posted')).toHaveLength(50);
    expect(screen.getAllByTestId('lane')[0].textContent).toContain('A1');
    expect(screen.getAllByTestId('lane')[0].textContent).toContain('Alice');
    expect(screen.getByTestId('lanes-legend').textContent).toContain('Thinking');

    const openRequest = vi.fn();
    act(() => useUser.setState({ openRequest }));
    fireEvent.click(screen.getAllByTestId('lane')[2]);
    expect(openRequest).toHaveBeenCalledWith('c1:3');

    fireEvent.mouseMove(screen.getAllByTestId('lane')[1]);
    expect(screen.getByTestId('lane-tip').textContent).toContain('Agent A2');
    expect(screen.getByTestId('lane-tip').textContent).toContain('@Chorus job 2');

    fireEvent.click(screen.getByTestId('activity-tab-agents'));
    expect(screen.queryByTestId('lanes')).toBeNull();
    expect(screen.getByTestId('activity-panel').className).toContain('w-[320px]');
  });

  it('marks open segments while a run is in flight', () => {
    render(<ActivityPanel />);
    fireEvent.click(screen.getByTestId('activity-tab-lanes'));
    feed(parallel50().filter((e) => e.t <= 3));
    expect(screen.getByTestId('lanes').hasAttribute('data-active')).toBe(true);
    expect(screen.getAllByTestId('lane-seg').filter((g) => g.dataset.open).length).toBe(50);
    expect(screen.getByTestId('lanes-summary').textContent).toMatch(/^50 agents · 50 working · 0 done/);
  });

  it('opens on Lanes for a trace', () => {
    useUser.setState({ trace: 'test_parallel' });
    render(<ActivityPanel />);
    expect(screen.getByTestId('activity-tab-lanes').getAttribute('aria-selected')).toBe('true');
    expect(screen.getByTestId('lanes')).toBeTruthy();
  });
});
