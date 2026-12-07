// The zustand store: server metadata, the live chat (events appended from the
// WebSocket), the replay (a whole trace plus an index), and UI selection.
import { useEffect, useReducer } from 'react';
import { create } from 'zustand';
import { api, ChatSocket, type ChatMode, type Config, type ScenarioInfo, type TraceFile, type TraceInfo } from '../api';
import { describe, type Described } from './describe';
import { chatThreads, inFlight, initialState, reduce, type UIState } from './reducer';
import { advance, duration, fold, indexAtTime, labelsOf, origin, timeAtIndex } from './replay';
import type { ChorusEvent } from './types.gen';

export const PERSONAS = ['Alice', 'Bob', 'Carol', 'Dave'] as const;
export const SPEEDS_RUN = [1, 2, 4, 8] as const;
export const SPEEDS_REPLAY = [0.5, 1, 2, 4, 8] as const;

export interface Focus extends Described {
  eid: number;
  at: number; // performance.now() when it was shown
  /** Set while stepping or scrubbing: the caption stays up. */
  pinned: boolean;
}

interface LiveSlice {
  chatId: string | null;
  mode: ChatMode;
  scenario: string | null;
  speed: number;
  serial: boolean;
  events: ChorusEvent[];
  state: UIState;
  lastWall: number; // performance.now() at the latest event
  starting: boolean;
}

interface ReplaySlice {
  trace: { name: string; scenario: string; tag: string } | null;
  events: ChorusEvent[];
  labels: Record<string, string>;
  index: number; // events[0..index) are visible
  pos: number; // playhead, seconds from the trace's first event
  playing: boolean;
  speed: number;
  pauseOnStale: boolean;
  state: UIState;
  loading: boolean;
}

export interface RunForm {
  scenario: string;
  mode: ChatMode;
  speed: number;
  serial: boolean;
}

export interface ThreadsOpen {
  allOpen: boolean;
  over: Record<number, boolean>; // host message seq -> open
}
const closedThreads = (): ThreadsOpen => ({ allOpen: false, over: {} });
export const threadOpen = (th: ThreadsOpen, seq: number) => th.over[seq] ?? th.allOpen;

export interface Store {
  tab: 'live' | 'replay';
  config: Config | null;
  scenarios: ScenarioInfo[];
  traces: TraceInfo[];
  conn: 'idle' | 'connecting' | 'open' | 'reconnecting';
  error: string | null;
  form: RunForm;
  live: LiveSlice;
  replay: ReplaySlice;
  selected: string | null;
  replyTo: number | null;
  /** Which reply threads are open in the chat: a default for all, plus per-host-message overrides. */
  threads: ThreadsOpen;
  persona: string;
  focus: Focus | null;
  /** Largest extent (seconds) seen per scenario, so two runs of one scenario share a time scale. */
  extents: Record<string, number>;

  init: () => Promise<void>;
  setTab: (tab: 'live' | 'replay') => void;
  setForm: (patch: Partial<RunForm>) => void;
  runScenario: () => Promise<void>;
  sendMessage: (text: string) => Promise<void>;
  killAgent: (agentId: string) => Promise<void>;
  ingest: (events: ChorusEvent[]) => void;
  loadTrace: (name: string) => Promise<void>;
  loadTraceData: (trace: TraceFile) => void;
  play: () => void;
  pause: () => void;
  step: (delta: 1 | -1) => void;
  seekIndex: (index: number) => void;
  seekPos: (pos: number) => void;
  tick: (dt: number) => void;
  setReplaySpeed: (speed: number) => void;
  setPauseOnStale: (on: boolean) => void;
  select: (requestId: string | null) => void;
  setReplyTo: (seq: number | null) => void;
  toggleThread: (seq: number) => void;
  setAllThreads: (open: boolean) => void;
  setPersona: (name: string) => void;
  clearError: () => void;
}

const emptyLive = (): LiveSlice => ({
  chatId: null,
  mode: 'mock',
  scenario: null,
  speed: 1,
  serial: false,
  events: [],
  state: initialState(),
  lastWall: 0,
  starting: false,
});

const emptyReplay = (): ReplaySlice => ({
  trace: null,
  events: [],
  labels: {},
  index: 0,
  pos: 0,
  playing: false,
  speed: 1,
  pauseOnStale: true,
  state: initialState(),
  loading: false,
});

const wall = () => (typeof performance !== 'undefined' ? performance.now() : Date.now());

/** Caption lifetime: 1.5 s divided by the playback speed (SPEC 9.4). */
export const captionMs = (speed: number) => 1500 / Math.max(speed, 0.1);

function focusOf(ev: ChorusEvent, label: (rid: string) => string, pinned: boolean): Focus {
  return { ...describe(ev, label), eid: ev.eid, at: wall(), pinned };
}

/**
 * Choose the caption after a batch of events. A major event always takes it; a
 * minor one only when the caption on screen is minor or has run its time.
 */
function nextFocus(prev: Focus | null, batch: ChorusEvent[], label: (rid: string) => string, speed: number): Focus | null {
  if (!batch.length) return prev;
  let pick: Focus | null = null;
  for (let i = batch.length - 1; i >= 0 && !pick; i--) {
    const f = focusOf(batch[i], label, false);
    if (f.major) pick = f;
  }
  if (pick) return pick;
  const last = focusOf(batch[batch.length - 1], label, false);
  if (!prev || !prev.major || prev.pinned || wall() - prev.at > captionMs(speed)) return last;
  return prev;
}

const extentKey = (scenario: string | null, speed: number) => `${scenario ?? ''}@${speed}`;
export const REPLAY_SPEED_KEY = 0; // replayed traces share one scale per scenario

let socket: ChatSocket | null = null;
let pending: ChorusEvent[] = [];
let flushTimer: ReturnType<typeof setTimeout> | null = null;
let raf = 0;
let lastFrame = 0;

const hasRaf = typeof requestAnimationFrame === 'function';
function startLoop() {
  stopLoop();
  lastFrame = wall();
  const frame = () => {
    const now = wall();
    const dt = (now - lastFrame) / 1000;
    lastFrame = now;
    const s = useStore.getState();
    if (!s.replay.playing) return;
    s.tick(Math.min(dt, 0.25));
    if (useStore.getState().replay.playing) raf = hasRaf ? requestAnimationFrame(frame) : (setTimeout(frame, 33) as unknown as number);
  };
  raf = hasRaf ? requestAnimationFrame(frame) : (setTimeout(frame, 33) as unknown as number);
}
function stopLoop() {
  if (!raf) return;
  if (hasRaf) cancelAnimationFrame(raf);
  else clearTimeout(raf);
  raf = 0;
}

export const useStore = create<Store>((set, get) => {
  const fail = (e: unknown) => set({ error: e instanceof Error ? e.message : String(e) });

  function connect(chatId: string) {
    socket?.close();
    pending = [];
    socket = new ChatSocket(
      chatId,
      0,
      (ev) => {
        pending.push(ev);
        // Coalesce bursts (the backlog arrives as many frames) into one render.
        flushTimer ??= setTimeout(() => {
          flushTimer = null;
          const batch = pending;
          pending = [];
          get().ingest(batch);
        }, 16);
      },
      (status) => {
        if (get().live.chatId !== chatId) return;
        set({ conn: status === 'closed' ? 'idle' : status });
      },
    );
  }

  function showReplay(index: number, patch: Partial<ReplaySlice>, pinned: boolean) {
    const r = get().replay;
    const i = Math.max(0, Math.min(index, r.events.length));
    const state = fold(r.events, i, { state: r.state, index: r.index });
    const label = (rid: string) => r.labels[rid] ?? rid;
    const focus = i > 0 ? focusOf(r.events[i - 1], label, pinned) : null;
    set({ replay: { ...r, ...patch, index: i, state }, focus });
  }

  return {
    tab: 'live',
    config: null,
    scenarios: [],
    traces: [],
    conn: 'idle',
    error: null,
    form: { scenario: '', mode: 'mock', speed: 1, serial: false },
    live: emptyLive(),
    replay: emptyReplay(),
    selected: null,
    replyTo: null,
    threads: closedThreads(),
    persona: PERSONAS[0],
    focus: null,
    extents: {},

    async init() {
      const [config, scenarios, traces] = await Promise.allSettled([api.config(), api.scenarios(), api.traces()]);
      const patch: Partial<Store> = {};
      if (config.status === 'fulfilled') patch.config = config.value;
      if (scenarios.status === 'fulfilled') {
        patch.scenarios = scenarios.value;
        const names = scenarios.value.map((s) => s.name);
        const pick = names.includes('worked_example') ? 'worked_example' : (names[0] ?? '');
        if (!names.includes(get().form.scenario)) patch.form = { ...get().form, scenario: pick };
      }
      // Default to the real model whenever the server says it is available.
      if (config.status === 'fulfilled' && config.value.live_available) patch.form = { ...(patch.form ?? get().form), mode: 'live' };
      if (traces.status === 'fulfilled') patch.traces = traces.value;
      if (config.status === 'rejected' && !get().replay.trace) patch.error = 'Cannot reach the Chorus server';
      set(patch);
    },

    setTab(tab) {
      if (tab === get().tab) return;
      if (tab === 'live') get().pause();
      set({ tab, selected: null, replyTo: null, focus: null, threads: closedThreads() });
    },

    setForm(patch) {
      const modeChanged = patch.mode !== undefined && patch.mode !== get().form.mode;
      set({ form: { ...get().form, ...patch } });
      // A chat's mode is fixed when it is created, so picking another mode starts a fresh chat:
      // the next typed message (or Run) creates it in the new mode.
      if (modeChanged && get().live.chatId && !get().live.starting) {
        socket?.close();
        socket = null;
        set({ live: emptyLive(), selected: null, replyTo: null, focus: null, threads: closedThreads() });
      }
    },

    async runScenario() {
      const { form } = get();
      if (!form.scenario || get().live.starting) return;
      socket?.close();
      socket = null;
      set({
        live: { ...emptyLive(), mode: form.mode, scenario: form.scenario, speed: form.mode === 'mock' ? form.speed : 1, serial: form.serial, starting: true },
        selected: null,
        replyTo: null,
        threads: closedThreads(),
        focus: null,
        error: null,
        conn: 'idle',
      });
      try {
        const body: { mode: ChatMode; speed?: number; serial?: boolean } = { mode: form.mode };
        if (form.mode === 'mock') body.speed = form.speed;
        if (form.serial) body.serial = true;
        const { chat_id } = await api.runScenario(form.scenario, body);
        set({ live: { ...get().live, chatId: chat_id, starting: false } });
        connect(chat_id);
      } catch (e) {
        set({ live: { ...get().live, starting: false } });
        fail(e);
      }
    },

    async sendMessage(text) {
      const body = text.trim();
      if (!body) return;
      try {
        let chatId = get().live.chatId;
        if (!chatId) {
          // Typing with no chat yet: create one in the picked mode first.
          const mode = get().form.mode;
          const created = await api.createChat(mode);
          chatId = created.chat_id;
          set({ live: { ...emptyLive(), chatId, mode }, error: null, threads: closedThreads() });
          connect(chatId);
        }
        const replyTo = get().replyTo;
        set({ replyTo: null });
        if (replyTo !== null) {
          // The reply lands in a thread: open it so the sender sees their message.
          const root = chatThreads(get().live.state).rootOf[replyTo] ?? replyTo;
          const th = get().threads;
          set({ threads: { ...th, over: { ...th.over, [root]: true } } });
        }
        await api.postMessage(chatId, get().persona, body, replyTo);
      } catch (e) {
        fail(e);
      }
    },

    async killAgent(agentId) {
      const chatId = get().live.chatId;
      if (!chatId) return;
      try {
        await api.killAgent(chatId, agentId);
      } catch (e) {
        fail(e);
      }
    },

    ingest(batch) {
      const live = get().live;
      let state = live.state;
      const fresh: ChorusEvent[] = [];
      for (const ev of batch) {
        if (ev.chat_id !== live.chatId || ev.eid <= state.lastEid) continue;
        state = reduce(state, ev);
        fresh.push(ev);
      }
      if (!fresh.length) return;
      const label = (rid: string) => state.requests[rid]?.label ?? rid;
      const patch: Partial<Store> = {
        live: { ...live, events: [...live.events, ...fresh], state, lastWall: wall() },
      };
      if (get().tab === 'live') patch.focus = nextFocus(get().focus, fresh, label, 1);
      const scenario = live.scenario ?? state.run?.scenario ?? null;
      if (scenario) {
        const key = extentKey(scenario, live.speed);
        const seen = state.now - (state.t0 ?? state.now);
        if (seen > (get().extents[key] ?? 0)) patch.extents = { ...get().extents, [key]: seen };
      }
      set(patch);
    },

    async loadTrace(name) {
      get().pause();
      set({ replay: { ...get().replay, loading: true }, error: null });
      try {
        get().loadTraceData(await api.trace(name));
      } catch (e) {
        set({ replay: { ...get().replay, loading: false } });
        fail(e);
      }
    },

    loadTraceData(trace) {
      stopLoop();
      const events = [...trace.events].sort((a, b) => a.eid - b.eid);
      const key = extentKey(trace.scenario, REPLAY_SPEED_KEY);
      set({
        tab: 'replay',
        replay: {
          ...emptyReplay(),
          trace: { name: trace.name, scenario: trace.scenario, tag: trace.tag },
          events,
          labels: labelsOf(events),
          speed: get().replay.speed,
          pauseOnStale: get().replay.pauseOnStale,
        },
        extents: { ...get().extents, [key]: Math.max(get().extents[key] ?? 0, duration(events)) },
        selected: null,
        replyTo: null,
        threads: closedThreads(),
        focus: null,
      });
    },

    play() {
      const r = get().replay;
      if (!r.events.length || r.playing) return;
      if (r.index >= r.events.length) showReplay(0, { pos: 0 }, false); // at the end: start over
      set({ replay: { ...get().replay, playing: true } });
      startLoop();
    },

    pause() {
      stopLoop();
      const r = get().replay;
      if (r.playing) set({ replay: { ...r, playing: false }, focus: get().focus && { ...get().focus!, pinned: true } });
    },

    step(delta) {
      stopLoop();
      const r = get().replay;
      const i = Math.max(0, Math.min(r.index + delta, r.events.length));
      showReplay(i, { playing: false, pos: timeAtIndex(r.events, i) }, true);
    },

    seekIndex(index) {
      stopLoop();
      const r = get().replay;
      const i = Math.max(0, Math.min(index, r.events.length));
      showReplay(i, { playing: false, pos: timeAtIndex(r.events, i) }, true);
    },

    seekPos(pos) {
      stopLoop();
      const r = get().replay;
      const p = Math.max(0, Math.min(pos, duration(r.events)));
      showReplay(indexAtTime(r.events, p), { playing: false, pos: p }, true);
    },

    tick(dt) {
      const r = get().replay;
      if (!r.playing) return;
      const end = duration(r.events);
      const target = Math.min(r.pos + dt * r.speed, end);
      const adv = advance(r.events, r.index, target, r.pauseOnStale);
      const done = adv.index >= r.events.length && target >= end;
      const playing = !adv.paused && !done;
      const state = fold(r.events, adv.index, { state: r.state, index: r.index });
      const label = (rid: string) => r.labels[rid] ?? rid;
      let focus = nextFocus(get().focus, r.events.slice(r.index, adv.index), label, r.speed);
      if (!playing && focus) focus = { ...focus, pinned: true };
      set({ replay: { ...r, index: adv.index, pos: adv.pos, playing, state }, focus });
      if (!playing) stopLoop();
    },

    setReplaySpeed(speed) {
      set({ replay: { ...get().replay, speed } });
    },
    setPauseOnStale(on) {
      set({ replay: { ...get().replay, pauseOnStale: on } });
    },
    select(requestId) {
      set({ selected: requestId });
    },
    setReplyTo(seq) {
      set({ replyTo: seq });
    },
    toggleThread(seq) {
      const th = get().threads;
      set({ threads: { ...th, over: { ...th.over, [seq]: !threadOpen(th, seq) } } });
    },
    setAllThreads(open) {
      set({ threads: { allOpen: open, over: {} } });
    },
    setPersona(name) {
      set({ persona: name });
    },
    clearError() {
      set({ error: null });
    },
  };
});

// ---- selectors and hooks ----

export const viewState = (s: Store): UIState => (s.tab === 'replay' ? s.replay.state : s.live.state);
export const isReplay = (s: Store) => s.tab === 'replay';

/** What the mode badge says: REPLAY, or the current chat's mode (the picked mode before any chat). */
export function badgeOf(s: Store): { kind: 'MOCK' | 'LIVE' | 'REPLAY'; detail: string | null } {
  if (s.tab === 'replay') return { kind: 'REPLAY', detail: s.replay.trace?.name ?? null };
  const mode = s.live.chatId || s.live.starting ? s.live.mode : s.form.mode;
  return mode === 'live' ? { kind: 'LIVE', detail: s.config?.agent_model ?? null } : { kind: 'MOCK', detail: null };
}

/** The scenario the visible run belongs to, if any. */
export function viewScenario(s: Store): string | null {
  if (s.tab === 'replay') return s.replay.trace?.scenario ?? s.replay.state.run?.scenario ?? null;
  return s.live.scenario ?? s.live.state.run?.scenario ?? null;
}

/**
 * Seconds the timeline must span. It is the largest of: what this run has shown,
 * the scenario's scripted duration, and the longest earlier run of the same
 * scenario, so a serial and a concurrent run are drawn to one scale.
 */
export function viewExtent(s: Store): number {
  const scenario = viewScenario(s);
  const info = s.scenarios.find((x) => x.name === scenario);
  if (s.tab === 'replay') {
    return Math.max(duration(s.replay.events), info?.duration_s ?? 0, s.extents[extentKey(scenario, REPLAY_SPEED_KEY)] ?? 0);
  }
  const st = s.live.state;
  const speed = s.live.speed || 1;
  return Math.max(st.now - (st.t0 ?? st.now), (info?.duration_s ?? 0) / speed, scenario ? (s.extents[extentKey(scenario, speed)] ?? 0) : 0);
}

/**
 * The display clock, in engine seconds. Replay: the playhead. Live: the latest
 * event's t plus the wall time since it arrived, so countdowns and the playhead
 * keep moving between events.
 */
export function useNow(): number {
  const tab = useStore((s) => s.tab);
  const replayNow = useStore((s) => origin(s.replay.events) + s.replay.pos);
  const liveNow = useStore((s) => s.live.state.now);
  const lastWall = useStore((s) => s.live.lastWall);
  const ticking = useStore((s) => s.tab === 'live' && s.live.state.count > 0 && s.conn === 'open');
  const [, bump] = useReducer((x: number) => x + 1, 0);
  useEffect(() => {
    if (!ticking) return;
    const id = setInterval(bump, 100);
    return () => clearInterval(id);
  }, [ticking]);
  if (tab === 'replay') return replayNow;
  return ticking ? liveNow + (wall() - lastWall) / 1000 : liveNow;
}

/** The timeline playhead: the display clock while work is in flight, else the latest event. */
export function usePlayhead(): number {
  const now = useNow();
  const tab = useStore((s) => s.tab);
  const st = useStore(viewState);
  if (tab === 'replay') return now;
  return inFlight(st) > 0 && !st.run?.finished ? now : st.now;
}
