// Lanes keeps its own fold of the events the chat store ingests (via the store's generic
// `onEvents` tap), plus the anchor that maps the wall clock to the chat's clock.
import { create } from 'zustand';
import { onEvents } from '../store';
import type { ChorusEvent } from '../../state/types.gen';
import { emptyLanes, foldLanes, type LanesState } from './fold';

/** A replayed backlog may be anchored to its events' own timestamps, but never further back than this. */
const MAX_REPLAY_AGE_MS = 10 * 60_000;

export interface LanesStore {
  fold: LanesState;
  /** Chat time `t` was the present at wall-clock `wall` (ms). */
  anchor: { t: number; wall: number };
}

export const useLanes = create<LanesStore>(() => ({ fold: emptyLanes(), anchor: { t: 0, wall: 0 } }));

export function ingestLanes(events: ChorusEvent[], wallNow = Date.now()) {
  if (!events.length) return;
  const before = useLanes.getState().fold;
  let fold = before;
  for (const ev of events) fold = foldLanes(fold, ev);
  // Live events are "now" when they arrive. A backlog replayed into an empty fold (reload) is
  // anchored to its last event's timestamp instead, so bars still open keep their real length.
  let wall = wallNow;
  const replay = before.chatId !== fold.chatId || before.lastEid === 0;
  if (replay) {
    const at = Date.parse(fold.lastTs);
    if (Number.isFinite(at)) wall = Math.max(wallNow - MAX_REPLAY_AGE_MS, Math.min(wallNow, at));
  }
  useLanes.setState({ fold, anchor: { t: fold.lastT, wall } });
}

/** The present on the chat's clock: event time, extended by the wall clock since the last event. */
export function chatNow(anchor: LanesStore['anchor'], wallNow = Date.now()): number {
  return anchor.t + Math.max(0, wallNow - anchor.wall) / 1000;
}

let unsubscribe: (() => void) | null = null;
/** Start following the chat store's events (idempotent). */
export function startLanes() {
  unsubscribe ??= onEvents((events) => ingestLanes(events));
}
/** Tests: forget everything. */
export function resetLanes() {
  useLanes.setState({ fold: emptyLanes(), anchor: { t: 0, wall: 0 } });
}
