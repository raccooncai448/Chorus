// State of the chat view: one chat, folded from its events, plus read marks, toasts,
// co-workers and the scripted traces ("Play trace") that run in a locked chat.
import { create } from 'zustand';
import { api, ApiError, ChatSocket, type ChatMode, type Config, type CoworkerLevel, type DemoInfo } from '../api';
import { PERSONAS } from '../components/Mentions';
import { chatThreads, initialState, reduce, type UIState } from '../state/reducer';
import type { ChorusEvent } from '../state/types.gen';
import { emptyToolbox, foldToolbox, foldWork, ME, type Toolbox, type Work } from './logic';

export const LEVELS: { id: CoworkerLevel; name: string; help: string }[] = [
  { id: 'off', name: 'Off', help: 'Just you and Chorus.' },
  { id: 'low', name: 'Low', help: 'Only speak when you @ them.' },
  { id: 'high', name: 'High', help: 'A busy desk, chatting and working on their own things.' },
];
const isLevel = (v: unknown): v is CoworkerLevel => LEVELS.some((l) => l.id === v);

const CHAT_KEY = 'chorus.user.chat';
const LEVEL_KEY = 'chorus.user.coworkers';
const ACTIVITY_KEY = 'chorus.user.activity';
/** From this window width up, the thread pane and the Activity panel fit side by side. */
export const BOTH_PANELS_PX = 1360;
const roomForBoth = () => typeof window !== 'undefined' && window.innerWidth >= BOTH_PANELS_PX;
/** Dev aid: `?chat=<id>` attaches the view to an existing chat. */
const chatParam = () => {
  try {
    return new URLSearchParams(location.search).get('chat');
  } catch {
    return null;
  }
};
const readKey = (chatId: string) => `chorus.user.read.${chatId}`;
/** Safety net: a typing line whose off frame got lost ends by itself after this long. */
export const TYPING_MS = 60_000;
const RETRY_MS = 3000;
export const TOAST_MS = 4000;

const session = {
  get(key: string): string | null {
    try {
      return sessionStorage.getItem(key);
    } catch {
      return null;
    }
  },
  set(key: string, value: string | null) {
    try {
      if (value === null) sessionStorage.removeItem(key);
      else sessionStorage.setItem(key, value);
    } catch {
      /* storage unavailable: the chat just will not survive a reload */
    }
  },
};

export interface Toast {
  id: number;
  seq: number;
  /** The root of the thread the message is in, or null for a top-level message. */
  host: number | null;
  sender: string;
  isAgent: boolean;
  title: string;
  body: string;
}

/** Progress of the trace playing in this chat, from the socket's `demo` frames. */
export interface DemoProgress {
  name: string;
  status: 'playing' | 'finished';
  /** Scripted messages posted so far, of `steps`. */
  step: number;
  steps: number;
}

export interface UserStore {
  config: Config | null;
  /** /api/config could not be fetched; boot retries on a timer. */
  serverDown: boolean;
  mode: ChatMode;
  chatId: string | null;
  conn: 'idle' | 'connecting' | 'open' | 'reconnecting';
  state: UIState;
  /** Message seq -> wall-clock ms, from the `ts` of the event that carried it. */
  ts: Record<number, number>;
  read: Record<number, true>;
  /** The root message of the thread shown in the thread pane, or null when the pane is closed. */
  thread: number | null;
  /** Per-request tool calls in flight and wall-clock marks, for the Activity panel. */
  work: Work;
  /** The tools this chat's workers wrote, folded from the same events (a new chat starts empty). */
  toolbox: Toolbox;
  /** The traces the server can play (GET /api/demos); empty when it has none. */
  demos: DemoInfo[];
  /** Name of the trace this chat plays, or null for a normal chat. A trace chat is locked: nobody can post. */
  trace: string | null;
  demo: DemoProgress | null;
  /** The trace being started (the play request is in flight). */
  starting: string | null;
  /** The Activity panel is open (kept in sessionStorage). */
  activityOpen: boolean;
  /** Which of the two right-hand panels was opened last; Escape closes that one first. */
  lastPanel: 'thread' | 'activity' | null;
  coworkersAvailable: boolean;
  level: CoworkerLevel;
  names: string[];
  /** Sender -> wall-clock ms at which their "is typing" line expires, in the order they started. */
  typing: Record<string, number>;
  toasts: Toast[];
  /** A request to scroll to a message (toast click); `n` makes repeats distinct. */
  jump: { seq: number; host: number | null; n: number } | null;
  /** Text an empty-state suggestion wants in the composer; `n` makes repeats distinct. */
  prefill: { text: string; n: number } | null;
  resetting: boolean;
  error: string | null;

  boot: () => Promise<void>;
  ingest: (events: ChorusEvent[]) => void;
  /**
   * A transient socket frame: {"type":"typing","sender":"Alice","on":true|false} (no `on` means true),
   * or {"type":"demo","name":"...","status":"playing"|"finished","step":3,"steps":7}.
   */
  frame: (frame: Record<string, unknown>) => void;
  /** Post to the channel, or with `replyTo` into a thread (`broadcast`: also show it in the channel). */
  send: (text: string, opts?: { replyTo?: number | null; broadcast?: boolean }) => Promise<void>;
  setLevel: (level: CoworkerLevel) => Promise<void>;
  reset: () => Promise<void>;
  /** Start a scripted trace: the server creates a chat and posts into it; the view switches to that chat. */
  playDemo: (name: string) => Promise<void>;
  openThread: (root: number) => void;
  closeThread: () => void;
  toggleActivity: (open?: boolean) => void;
  /** Escape: close the right-hand panel opened last. Returns whether one was open. */
  closeTopPanel: () => boolean;
  /** The window got narrower: keep only the panel opened last. */
  fitPanels: () => void;
  /** Open a request's thread and scroll the channel to the message that started it. */
  openRequest: (requestId: string) => void;
  markRead: (seqs: number[]) => void;
  pushToast: (t: Omit<Toast, 'id'>) => void;
  dismissToast: (id: number) => void;
  jumpTo: (seq: number, host: number | null) => void;
  suggest: (text: string) => void;
  clearError: () => void;
}

let socket: ChatSocket | null = null;
let pending: ChorusEvent[] = [];
let flushTimer: ReturnType<typeof setTimeout> | null = null;
let typingTimer: ReturnType<typeof setTimeout> | null = null;
let retryTimer: ReturnType<typeof setTimeout> | null = null;
let booting: Promise<void> | null = null;
let creating: Promise<string | null> | null = null;
let toastId = 0;

/** Generic tap on the event stream: called with each batch of events the store accepted, in order. */
type EventsListener = (events: ChorusEvent[]) => void;
const eventListeners = new Set<EventsListener>();
export function onEvents(fn: EventsListener): () => void {
  eventListeners.add(fn);
  return () => void eventListeners.delete(fn);
}

const emptyChat = () => ({
  chatId: null as string | null,
  state: initialState(),
  ts: {} as Record<number, number>,
  read: {} as Record<number, true>,
  thread: null as number | null,
  work: {} as Work,
  toolbox: emptyToolbox(),
  trace: null as string | null,
  demo: null as DemoProgress | null,
  typing: {} as Record<string, number>,
  toasts: [] as Toast[],
  jump: null as UserStore['jump'],
});

function loadRead(chatId: string): Record<number, true> {
  const out: Record<number, true> = {};
  try {
    for (const s of JSON.parse(session.get(readKey(chatId)) ?? '[]') as number[]) out[s] = true;
  } catch {
    /* corrupt: start with nothing read */
  }
  return out;
}

export const useUser = create<UserStore>((set, get) => {
  const fail = (e: unknown) => set({ error: e instanceof Error ? e.message : String(e) });

  function pruneTyping() {
    typingTimer = null;
    const now = Date.now();
    const typing = Object.fromEntries(Object.entries(get().typing).filter(([, until]) => until > now));
    set({ typing });
    const next = Math.min(...Object.values(typing));
    if (Number.isFinite(next)) typingTimer = setTimeout(pruneTyping, Math.max(50, next - now));
  }

  function setActivity(open: boolean) {
    if (get().activityOpen === open) return;
    set({ activityOpen: open });
    session.set(ACTIVITY_KEY, open ? '1' : null);
  }

  function connect(chatId: string) {
    socket?.close();
    pending = [];
    socket = new ChatSocket(
      chatId,
      0,
      (ev) => {
        pending.push(ev);
        flushTimer ??= setTimeout(() => {
          flushTimer = null;
          const batch = pending;
          pending = [];
          get().ingest(batch);
        }, 16);
      },
      (status) => {
        if (get().chatId !== chatId) return;
        set({ conn: status === 'closed' ? 'idle' : status });
        // Off frames sent while the socket was down are lost: nobody is typing until told again.
        if (status !== 'open' && Object.keys(get().typing).length) set({ typing: {} });
      },
      {
        onFrame: (frame) => {
          if (get().chatId === chatId) get().frame(frame);
        },
        // The server forgot this chat (restart, or deleted elsewhere): start over.
        onGone: () => {
          if (get().chatId === chatId) void fresh();
        },
      },
    );
  }

  /** Best effort: the server may already have forgotten the chat. */
  async function discard(chatId: string | null) {
    if (!chatId) return;
    try {
      await api.deleteChat(chatId);
    } catch {
      /* already gone, or an older server: the local wipe still happens */
    }
  }

  /** Switch the view to an existing chat: a fresh fold and a new socket that replays it from the start. */
  function attach(chatId: string, extra: Partial<UserStore> = {}) {
    socket?.close();
    socket = null;
    const old = get().chatId;
    if (old && old !== chatId) session.set(readKey(old), null);
    session.set(CHAT_KEY, chatId);
    set({ ...emptyChat(), chatId, read: loadRead(chatId), conn: 'idle', ...extra });
    connect(chatId);
  }

  /** Drop the current chat locally and create a new, empty one. */
  function fresh(): Promise<string | null> {
    creating ??= (async () => {
      socket?.close();
      socket = null;
      const old = get().chatId;
      if (old) session.set(readKey(old), null);
      session.set(CHAT_KEY, null);
      set({ ...emptyChat(), conn: 'idle' });
      const level = get().coworkersAvailable ? get().level : undefined;
      let mode = get().mode;
      try {
        let created: { chat_id: string };
        try {
          created = await api.createUserChat(mode, level);
        } catch (e) {
          if (mode !== 'live') throw e;
          // Live was promised but refused: fall back to scripted replies.
          mode = 'mock';
          created = await api.createUserChat(mode, level);
        }
        session.set(CHAT_KEY, created.chat_id);
        set({ chatId: created.chat_id, mode, error: null });
        connect(created.chat_id);
        return created.chat_id;
      } catch (e) {
        fail(e);
        return null;
      } finally {
        creating = null;
      }
    })();
    return creating;
  }

  async function boot() {
    let config: Config;
    try {
      config = await api.config();
    } catch {
      set({ serverDown: true });
      retryTimer ??= setTimeout(() => {
        retryTimer = null;
        booting = null;
        void get().boot();
      }, RETRY_MS);
      return;
    }
    const available = config.coworkers_available === true;
    const saved = session.get(LEVEL_KEY);
    set({
      config,
      serverDown: false,
      mode: config.live_available ? 'live' : 'mock',
      coworkersAvailable: available,
      level: available ? (isLevel(saved) ? saved : 'low') : 'off',
    });
    void api.demos().then(
      (r) => set({ demos: Array.isArray(r?.demos) ? r.demos : [] }),
      () => undefined, // an older server: no traces to play
    );
    const chatId = chatParam() ?? session.get(CHAT_KEY);
    if (!chatId) {
      await fresh();
      return;
    }
    // Reattach: the socket replays the backlog from since=0, or reports the chat gone.
    attach(chatId);
    if (available) {
      try {
        const info = await api.coworkers(chatId);
        if (get().chatId === chatId && isLevel(info.activity)) {
          set({ level: info.activity, names: info.names?.length ? info.names : get().names, coworkersAvailable: info.available !== false });
        }
      } catch {
        /* the socket decides whether the chat is gone */
      }
    }
  }

  return {
    config: null,
    serverDown: false,
    mode: 'mock',
    conn: 'idle',
    ...emptyChat(),
    coworkersAvailable: false,
    level: 'off',
    names: [...PERSONAS],
    demos: [],
    starting: null,
    activityOpen: session.get(ACTIVITY_KEY) === '1',
    lastPanel: null,
    resetting: false,
    error: null,
    prefill: null,

    boot() {
      booting ??= boot();
      return booting;
    },

    ingest(batch) {
      const s = get();
      let state = s.state;
      let ts = s.ts;
      let typing = s.typing;
      let work = s.work;
      let toolbox = s.toolbox;
      const accepted: ChorusEvent[] = [];
      for (const ev of batch) {
        if (ev.chat_id !== s.chatId || ev.eid <= state.lastEid) continue;
        accepted.push(ev);
        state = reduce(state, ev);
        work = foldWork(work, ev);
        toolbox = foldToolbox(toolbox, ev);
        if (ev.type === 'message_logged' || ev.type === 'reply_posted') {
          const m = ev.payload.message;
          const at = Date.parse(ev.ts);
          if (ts[m.seq] === undefined && Number.isFinite(at)) ts = { ...ts, [m.seq]: at };
          if (typing[m.sender] !== undefined) {
            typing = { ...typing };
            delete typing[m.sender];
          }
        }
      }
      // The first event of a trace chat names its trace: run_started with payload.scenario.
      if (state !== s.state) set({ state, ts, typing, work, toolbox, trace: state.run?.scenario ?? s.trace });
      if (accepted.length) for (const fn of eventListeners) fn(accepted);
    },

    frame(frame) {
      if (frame.type === 'demo') {
        if (typeof frame.name !== 'string') return;
        const num = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? Math.max(0, v) : 0);
        const demo: DemoProgress = { name: frame.name, status: frame.status === 'finished' ? 'finished' : 'playing', step: num(frame.step), steps: num(frame.steps) };
        set({ demo, trace: get().trace ?? demo.name });
        return;
      }
      if (frame.type !== 'typing' || typeof frame.sender !== 'string' || frame.sender === ME) return;
      const typing = { ...get().typing };
      if (frame.on === false) {
        if (typing[frame.sender] === undefined) return;
        delete typing[frame.sender];
        set({ typing });
        return;
      }
      // Assigning to an existing key keeps its place, so a repeated on-frame does not reorder the line.
      typing[frame.sender] = Date.now() + TYPING_MS;
      set({ typing });
      typingTimer ??= setTimeout(pruneTyping, TYPING_MS);
    },

    async send(text, opts) {
      const body = text.trim();
      if (!body || get().trace !== null) return; // a trace chat is locked
      const replyTo = opts?.replyTo ?? null;
      try {
        let chatId = get().chatId ?? (await fresh());
        if (!chatId) return;
        try {
          await api.postMessage(chatId, ME, body, replyTo, replyTo !== null && opts?.broadcast === true);
        } catch (e) {
          if (!(e instanceof ApiError) || e.status !== 404) throw e;
          chatId = await fresh(); // the chat vanished under us: say it in a new one
          if (chatId) await api.postMessage(chatId, ME, body, null);
        }
      } catch (e) {
        fail(e);
      }
    },

    async setLevel(level) {
      const before = get().level;
      if (level === before) return;
      set({ level });
      session.set(LEVEL_KEY, level);
      const chatId = get().chatId;
      if (!chatId) return;
      try {
        const info = await api.setCoworkers(chatId, level);
        if (get().chatId !== chatId) return;
        if (isLevel(info.activity)) set({ level: info.activity });
        if (info.names?.length) set({ names: info.names });
      } catch (e) {
        set({ level: before });
        session.set(LEVEL_KEY, before);
        fail(e);
      }
    },

    async reset() {
      if (get().resetting) return;
      set({ resetting: true });
      const chatId = get().chatId;
      socket?.close();
      socket = null;
      // A trace chat has co-workers off; the next chat goes back to the level the user chose.
      if (get().trace !== null && get().coworkersAvailable) {
        const saved = session.get(LEVEL_KEY);
        set({ level: isLevel(saved) ? saved : 'low' });
      }
      await discard(chatId);
      await fresh();
      set({ resetting: false });
    },

    async playDemo(name) {
      if (get().starting !== null || get().resetting) return;
      set({ starting: name });
      try {
        const { chat_id } = await api.playDemo(name);
        const old = get().chatId;
        attach(chat_id, { trace: name, error: null });
        get().toggleActivity(true);
        if (old !== chat_id) void discard(old);
      } catch (e) {
        fail(e);
      } finally {
        set({ starting: null });
      }
    },

    openThread(root) {
      set({ thread: root, lastPanel: 'thread' });
      if (!roomForBoth()) setActivity(false);
    },
    closeThread() {
      set({ thread: null });
    },
    toggleActivity(open) {
      const next = open ?? !get().activityOpen;
      setActivity(next);
      if (next) set({ lastPanel: 'activity', ...(roomForBoth() ? {} : { thread: null }) });
    },
    closeTopPanel() {
      const s = get();
      const thread = s.thread !== null;
      if (!thread && !s.activityOpen) return false;
      if (thread && (!s.activityOpen || s.lastPanel !== 'activity')) set({ thread: null });
      else setActivity(false);
      return true;
    },
    fitPanels() {
      const s = get();
      if (roomForBoth() || s.thread === null || !s.activityOpen) return;
      if (s.lastPanel === 'activity') set({ thread: null });
      else setActivity(false);
    },
    openRequest(requestId) {
      const s = get();
      const r = s.state.requests[requestId];
      if (!r || !s.state.messages[r.origin_seq]) return;
      const root = chatThreads(s.state).rootOf[r.origin_seq] ?? r.origin_seq;
      // With room for both the panel stays; otherwise the thread takes its place.
      get().openThread(root);
      set({ jump: { seq: root, host: null, n: (get().jump?.n ?? 0) + 1 } });
    },

    markRead(seqs) {
      const fresh_ = seqs.filter((s) => !get().read[s]);
      if (!fresh_.length) return;
      const read = { ...get().read };
      for (const s of fresh_) read[s] = true;
      set({ read, toasts: get().toasts.filter((t) => !read[t.seq]) });
      const chatId = get().chatId;
      if (chatId) session.set(readKey(chatId), JSON.stringify(Object.keys(read).map(Number)));
    },

    pushToast(t) {
      set({ toasts: [...get().toasts, { ...t, id: ++toastId }].slice(-3) });
    },
    dismissToast(id) {
      set({ toasts: get().toasts.filter((t) => t.id !== id) });
    },

    jumpTo(seq, host) {
      // A thread reply is shown in the thread pane; a top-level message in the channel.
      if (host !== null) get().openThread(host);
      set({ jump: { seq, host, n: (get().jump?.n ?? 0) + 1 }, toasts: get().toasts.filter((t) => t.seq !== seq) });
    },

    suggest(text) {
      set({ prefill: { text, n: (get().prefill?.n ?? 0) + 1 } });
    },
    clearError() {
      set({ error: null });
    },
  };
});

/** Tests: put the store back to a blank chat with the given id. */
export function resetUserStore(chatId: string | null = null) {
  socket?.close();
  socket = null;
  booting = null;
  if (typingTimer) clearTimeout(typingTimer);
  typingTimer = null;
  useUser.setState({ ...emptyChat(), chatId, activityOpen: session.get(ACTIVITY_KEY) === '1', lastPanel: null, config: null, serverDown: false, conn: 'idle', error: null, resetting: false, demos: [], starting: null });
}
