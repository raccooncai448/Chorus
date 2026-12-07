// Replay holds a whole trace and an index; the visible state is the fold of
// events[0..index). Scrubbing backward refolds from the start (SPEC 9.2).
import { initialState, reduce, type UIState } from './reducer';
import type { ChorusEvent } from './types.gen';

export function fold(events: readonly ChorusEvent[], n = events.length, from?: { state: UIState; index: number }): UIState {
  const end = Math.max(0, Math.min(n, events.length));
  let state = from && from.index <= end ? from.state : initialState();
  for (let i = from && from.index <= end ? from.index : 0; i < end; i++) state = reduce(state, events[i]);
  return state;
}

export const origin = (events: readonly ChorusEvent[]) => (events.length ? events[0].t : 0);

/** Length of the trace in seconds, from its first event to its last. */
export const duration = (events: readonly ChorusEvent[]) =>
  events.length ? events[events.length - 1].t - events[0].t : 0;

/** Number of events at or before `pos` seconds from the start. pos <= 0 means the empty start. */
export function indexAtTime(events: readonly ChorusEvent[], pos: number): number {
  if (pos <= 0) return 0;
  const t0 = origin(events);
  let lo = 0;
  let hi = events.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (events[mid].t - t0 <= pos + 1e-9) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}

/** Seconds from the start of the last visible event. */
export function timeAtIndex(events: readonly ChorusEvent[], index: number): number {
  if (index <= 0 || !events.length) return 0;
  return events[Math.min(index, events.length) - 1].t - origin(events);
}

export const isStale = (ev: ChorusEvent) => ev.type === 'gate_verdict' && ev.payload.verdict === 'stale';

export interface Tick {
  pos: number;
  kind: 'reply' | 'stale';
  eid: number;
}

/** Scrubber marks: one per reply, and a red one per stale verdict. */
export function ticks(events: readonly ChorusEvent[]): Tick[] {
  const t0 = origin(events);
  const out: Tick[] = [];
  for (const ev of events) {
    if (ev.type === 'reply_posted') out.push({ pos: ev.t - t0, kind: 'reply', eid: ev.eid });
    else if (isStale(ev)) out.push({ pos: ev.t - t0, kind: 'stale', eid: ev.eid });
  }
  return out;
}

/**
 * Advance playback from `index` so every event at or before `toPos` is visible.
 * With pauseOnStale, stops right after the first stale verdict crossed.
 */
export function advance(
  events: readonly ChorusEvent[],
  index: number,
  toPos: number,
  pauseOnStale: boolean,
): { index: number; pos: number; paused: boolean } {
  const t0 = origin(events);
  let i = index;
  while (i < events.length && events[i].t - t0 <= toPos + 1e-9) {
    i++;
    if (pauseOnStale && isStale(events[i - 1])) return { index: i, pos: events[i - 1].t - t0, paused: true };
  }
  return { index: i, pos: toPos, paused: false };
}

/** Request id -> label, read from every request row anywhere in the trace. */
export function labelsOf(events: readonly ChorusEvent[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const ev of events) {
    const p = ev.payload as { request?: { id: string; label: string } };
    if (p.request) out[p.request.id] = p.request.label;
  }
  return out;
}
