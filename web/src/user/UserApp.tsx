// The chat view: a Slack-style chat with Chorus (the assistant) and, optionally,
// simulated co-workers. It shows the conversation only, none of the internals.
import { useEffect, useMemo, useRef, useState } from 'react';
import { inFlight } from '../state/reducer';
import ActivityPanel, { ActivityIcon } from './ActivityPanel';
import { AppBadge, Avatar } from './bits';
import { ASSISTANT_NAME } from '../components/Mentions';
import { ME, otherSenders, traceStatus, typingLine, typists } from './logic';
import MessageList from './MessageList';
import { LEVELS, TOAST_MS, useUser, type Toast } from './store';
import ThreadPane from './ThreadPane';
import UserComposer, { CHANNEL } from './UserComposer';

function Presence({ ring }: { ring: string }) {
  return <span className={`absolute -bottom-0.5 -right-0.5 h-[9px] w-[9px] rounded-full bg-emerald-400 ring-2 ${ring}`} />;
}

function Member({ name, isAgent, you }: { name: string; isAgent?: boolean; you?: boolean }) {
  return (
    <li className="flex h-7 items-center gap-2 rounded-md px-2 text-[14px] text-white/70" data-testid="user-member" data-name={name}>
      <span className="relative shrink-0">
        <Avatar name={name} isAgent={!!isAgent} size={20} />
        <Presence ring="ring-[#1d1c2b]" />
      </span>
      <span className="truncate">{name}</span>
      {you && <span className="text-[13px] text-white/40">you</span>}
      {isAgent && <AppBadge dark />}
    </li>
  );
}

/** Everyone in the channel besides User and Chorus: the co-workers when on, plus anyone else who has posted (a trace's senders). */
function usePeople(): string[] {
  const coworkersOn = useUser((s) => s.coworkersAvailable && s.level !== 'off' && s.trace === null);
  const names = useUser((s) => s.names);
  const st = useUser((s) => s.state);
  return useMemo(() => {
    const base = coworkersOn ? names : [];
    return [...base, ...otherSenders(st, [ME, ...base])];
  }, [coworkersOn, names, st.seqs, st.messages]); // eslint-disable-line react-hooks/exhaustive-deps
}

function Sidebar() {
  const people = usePeople();
  const conn = useUser((s) => s.conn);
  return (
    <aside className="flex w-[240px] shrink-0 flex-col bg-[#1d1c2b]" data-testid="user-sidebar">
      <div className="flex h-[52px] shrink-0 items-center gap-2.5 border-b border-white/10 px-4">
        <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-accent-500 text-white">
          <svg width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" aria-hidden>
            <path d="M4 8v4M8 5v10M12 7v6M16 9v2" />
          </svg>
        </span>
        <span className="text-[17px] font-bold tracking-tight text-white">Chorus</span>
      </div>
      <nav className="scroll-thin min-h-0 flex-1 overflow-y-auto px-2 py-4">
        <h3 className="px-2 pb-1 text-[13px] font-medium text-white/45">Channels</h3>
        <ul>
          <li className="flex h-7 items-center gap-2 rounded-md bg-accent-600 px-2 text-[14px] font-semibold text-white" aria-current="page">
            <span className="w-5 text-center text-[15px] font-normal text-white/80">#</span>
            {CHANNEL}
          </li>
        </ul>
        <h3 className="px-2 pb-1 pt-5 text-[13px] font-medium text-white/45">Direct messages</h3>
        <ul className="space-y-px" data-testid="user-members">
          <Member name={ME} you />
          <Member name={ASSISTANT_NAME} isAgent />
          {people.map((n) => <Member key={n} name={n} />)}
        </ul>
      </nav>
      <div className="flex h-[52px] shrink-0 items-center gap-2.5 border-t border-white/10 px-4">
        <span className="relative shrink-0">
          <Avatar name={ME} isAgent={false} size={28} />
          <Presence ring="ring-[#1d1c2b]" />
        </span>
        <div className="min-w-0 leading-tight">
          <div className="text-[14px] font-semibold text-white">{ME}</div>
          <div className="text-[12px] text-white/45">{conn === 'reconnecting' ? 'Reconnecting…' : 'Active'}</div>
        </div>
      </div>
    </aside>
  );
}

function useDismiss(open: boolean, close: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) close();
    };
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && close();
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps
  return ref;
}

const headerBtn =
  'flex h-8 items-center gap-1.5 rounded-lg border border-ink-200 bg-white px-2.5 text-[13px] font-medium text-ink-700 hover:border-ink-300 hover:bg-ink-50 disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:border-ink-200 disabled:hover:bg-white';

function Chevron() {
  return (
    <svg width="9" height="9" viewBox="0 0 10 10" aria-hidden className="text-ink-400">
      <path d="M1.5 3.5 L5 7 L8.5 3.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function PlayIcon({ size = 11 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 12 12" fill="currentColor" aria-hidden>
      <path d="M3 1.700a.6.6 0 0 1 .9-.5l6.600 4.300a.6.6 0 0 1 0 1L3.900 10.800a.6.6 0 0 1-.9-.5V1.700Z" />
    </svg>
  );
}

/** "Play trace": start one of the server's scripted traces in a new, locked chat. */
function PlayTrace({ cramped }: { cramped: boolean }) {
  const demos = useUser((s) => s.demos);
  const liveOff = useUser((s) => s.config !== null && !s.config.live_available);
  const starting = useUser((s) => s.starting);
  const current = useUser((s) => s.trace);
  const playDemo = useUser((s) => s.playDemo);
  const [open, setOpen] = useState(false);
  const ref = useDismiss(open, () => setOpen(false));
  return (
    <div className="relative" ref={ref}>
      <button
        type="button"
        data-testid="trace-button"
        title={liveOff ? 'Traces need live mode, which is not available on this server' : 'Play a scripted trace'}
        aria-haspopup="true"
        aria-expanded={open}
        disabled={liveOff || starting !== null}
        onClick={() => setOpen(!open)}
        className={headerBtn}
      >
        <span className="text-ink-500">
          <PlayIcon />
        </span>
        {starting !== null ? 'Starting…' : cramped ? 'Trace' : 'Play trace'}
        <Chevron />
      </button>
      {open && (
        <div data-testid="trace-popover" role="menu" aria-label="Play trace" className="absolute right-0 top-full z-40 mt-2 w-[360px] rounded-xl border border-ink-200 bg-white p-1.5 shadow-xl">
          <div className="px-2.5 pb-1.5 pt-1.5">
            <div className="text-[14px] font-bold text-ink-900">Play trace</div>
            <div className="text-[13px] leading-5 text-ink-500">A scripted conversation, posted into a new chat. Input is locked while it plays.</div>
          </div>
          {demos.length === 0 && (
            <div className="px-2.5 pb-2 text-[13px] leading-5 text-ink-400" data-testid="trace-none">
              No traces available.
            </div>
          )}
          {demos.map((d) => (
            <button
              key={d.name}
              type="button"
              role="menuitem"
              data-testid="trace-option"
              data-name={d.name}
              onClick={() => {
                setOpen(false);
                void playDemo(d.name);
              }}
              className={`block w-full rounded-lg px-2.5 py-2 text-left ${d.name === current ? 'bg-accent-50' : 'hover:bg-ink-50'}`}
            >
              <span className="block truncate font-mono text-[12.5px] font-medium leading-5 text-ink-900">{d.name}</span>
              <span className="block text-[13px] leading-[18px] text-ink-500">{d.description}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function Coworkers({ cramped }: { cramped: boolean }) {
  const level = useUser((s) => s.level);
  const setLevel = useUser((s) => s.setLevel);
  // A trace chat has no co-workers and its cast is fixed.
  const locked = useUser((s) => s.trace !== null);
  const [wantOpen, setOpen] = useState(false);
  const open = wantOpen && !locked;
  const ref = useDismiss(open, () => setOpen(false));
  const current = locked ? LEVELS[0] : (LEVELS.find((l) => l.id === level) ?? LEVELS[0]);
  return (
    <div className="relative" ref={ref}>
      <button
        type="button"
        data-testid="coworkers-button"
        title={locked ? 'Co-workers are off while a trace plays' : 'Co-workers'}
        aria-haspopup="true"
        aria-expanded={open}
        disabled={locked}
        onClick={() => setOpen(!open)}
        className={headerBtn}
      >
        <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" aria-hidden className="text-ink-500">
          <circle cx="6" cy="5.5" r="2.3" />
          <path d="M1.800 13c.3-2.300 2-3.700 4.200-3.700s3.900 1.400 4.200 3.700M10.700 3.400a2.300 2.300 0 0 1 0 4.300M12.300 9.700c1.100.5 1.800 1.600 2 3.300" />
        </svg>
        {!cramped && 'Co-workers'}
        <span className={cramped ? '' : 'text-ink-400'}>{current.name}</span>
        <Chevron />
      </button>
      {open && (
        <div
          data-testid="coworkers-popover"
          role="radiogroup"
          aria-label="Co-worker activity"
          className="absolute right-0 top-full z-40 mt-2 w-[320px] rounded-xl border border-ink-200 bg-white p-1.5 shadow-xl"
        >
          <div className="px-2.5 pb-1.5 pt-1.5">
            <div className="text-[14px] font-bold text-ink-900">Co-workers</div>
            <div className="text-[13px] leading-5 text-ink-500">How lively Alice, Bob, Carol and Dave are in this channel.</div>
          </div>
          {LEVELS.map((l) => {
            const on = l.id === level;
            return (
              <button
                key={l.id}
                type="button"
                role="radio"
                aria-checked={on}
                data-testid={`coworkers-${l.id}`}
                onClick={() => {
                  void setLevel(l.id);
                  setOpen(false);
                }}
                className={`flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left ${on ? 'bg-accent-50' : 'hover:bg-ink-50'}`}
              >
                <span className={`mt-[3px] flex h-4 w-4 shrink-0 items-center justify-center rounded-full border ${on ? 'border-accent-600 bg-accent-600' : 'border-ink-300 bg-white'}`}>
                  {on && <span className="h-1.5 w-1.5 rounded-full bg-white" />}
                </span>
                <span className="min-w-0">
                  <span className="block text-[14px] font-semibold leading-5 text-ink-900">{l.name}</span>
                  <span className="block text-[13px] leading-[18px] text-ink-500">{l.help}</span>
                </span>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

function Reset() {
  const reset = useUser((s) => s.reset);
  const resetting = useUser((s) => s.resetting);
  const [asking, setAsking] = useState(false);
  const ref = useDismiss(asking, () => setAsking(false));
  if (!asking) {
    return (
      <button type="button" data-testid="reset-button" disabled={resetting} onClick={() => setAsking(true)} className={headerBtn}>
        {resetting ? 'Resetting…' : 'Reset'}
      </button>
    );
  }
  return (
    <div ref={ref} data-testid="reset-confirm" className="flex h-8 items-center gap-1 rounded-lg border border-ink-300 bg-white pl-2.5 pr-1 text-[13px]">
      <span className="mr-1 whitespace-nowrap text-ink-700">Delete all messages?</span>
      <button type="button" data-testid="reset-cancel" onClick={() => setAsking(false)} className="h-6 rounded-md px-2 font-medium text-ink-600 hover:bg-ink-100">
        Cancel
      </button>
      <button
        type="button"
        data-testid="reset-yes"
        autoFocus
        onClick={() => {
          setAsking(false);
          void reset();
        }}
        className="h-6 rounded-md bg-ink-900 px-2 font-semibold text-white hover:bg-ink-700"
      >
        Reset
      </button>
    </div>
  );
}

function Header() {
  const available = useUser((s) => s.coworkersAvailable);
  const activityOpen = useUser((s) => s.activityOpen);
  const toggleActivity = useUser((s) => s.toggleActivity);
  const working = useUser((s) => inFlight(s.state));
  // Thread pane and Activity panel both open: the channel column is narrow, so the header sheds detail.
  const cramped = useUser((s) => s.activityOpen && s.thread !== null);
  const members = 2 + usePeople().length;
  return (
    <header className="flex h-[52px] shrink-0 items-center gap-3 border-b border-ink-200 px-5">
      <h1 className="min-w-0 truncate text-[17px] font-bold tracking-tight text-ink-900">
        <span className="mr-0.5 font-normal text-ink-400">#</span>
        {CHANNEL}
      </h1>
      <span className={`shrink-0 items-center gap-1 whitespace-nowrap text-[13px] text-ink-500 ${cramped ? 'hidden' : 'flex'}`} data-testid="user-member-count">
        <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.500" strokeLinecap="round" aria-hidden>
          <circle cx="8" cy="5.500" r="2.500" />
          <path d="M3 13.500c.4-2.600 2.400-4 5-4s4.600 1.400 5 4" />
        </svg>
        {members} members
      </span>
      <div className="ml-auto flex shrink-0 items-center gap-2">
        <PlayTrace cramped={cramped} />
        {available && <Coworkers cramped={cramped} />}
        <Reset />
        <button
          type="button"
          data-testid="activity-button"
          aria-pressed={activityOpen}
          title={activityOpen ? 'Hide what Chorus is doing' : 'Show what Chorus is doing'}
          onClick={() => toggleActivity()}
          className={
            activityOpen
              ? 'flex h-8 items-center gap-1.5 rounded-lg border border-accent-200 bg-accent-50 px-2.5 text-[13px] font-semibold text-accent-700 hover:border-accent-300'
              : headerBtn
          }
        >
          <span className={activityOpen ? '' : 'text-ink-500'}>
            <ActivityIcon />
          </span>
          Activity
          {working > 0 && !activityOpen && (
            <span data-testid="activity-count" className="flex h-4 min-w-4 items-center justify-center rounded-full bg-accent-500 px-1 text-[11px] font-bold leading-none text-white">
              {working}
            </span>
          )}
        </button>
      </div>
    </header>
  );
}

function Banners() {
  const serverDown = useUser((s) => s.serverDown);
  const mock = useUser((s) => s.config !== null && s.mode === 'mock');
  const error = useUser((s) => s.error);
  const clearError = useUser((s) => s.clearError);
  const bar = 'flex h-8 shrink-0 items-center gap-2 border-b border-ink-200 bg-ink-50 px-5 text-[13px] text-ink-600';
  return (
    <>
      {serverDown && (
        <div className={bar} data-testid="user-banner-down">
          <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-ink-500" />
          Can't reach the Chorus server. Retrying…
        </div>
      )}
      {!serverDown && mock && (
        <div className={bar} data-testid="user-banner-mock">
          Running in mock mode: scripted replies
        </div>
      )}
      {error && !serverDown && (
        <div className={bar} data-testid="user-banner-error">
          <span className="min-w-0 flex-1 truncate">Something went wrong: {error}</span>
          <button type="button" onClick={clearError} className="rounded px-1.5 font-medium text-ink-600 hover:bg-ink-200">
            Dismiss
          </button>
        </div>
      )}
    </>
  );
}

/** Above the composer of a trace chat: which trace, how far along, and the way out. */
function TraceBanner() {
  const trace = useUser((s) => s.trace);
  const demo = useUser((s) => s.demo);
  const waiting = useUser((s) => inFlight(s.state) > 0);
  const runFinished = useUser((s) => s.state.run?.finished === true);
  const resetting = useUser((s) => s.resetting);
  const reset = useUser((s) => s.reset);
  if (trace === null) return null;
  const status = traceStatus(demo, waiting, runFinished);
  const done = status === 'Finished';
  return (
    <div className="mx-5 mb-2 flex h-9 shrink-0 items-center gap-2.5 rounded-lg border border-ink-200 bg-ink-50 pl-3 pr-1.5 text-[13px]" data-testid="trace-banner" data-status={done ? 'finished' : 'playing'}>
      <span className={`h-1.5 w-1.5 shrink-0 rounded-full ${done ? 'bg-ink-300' : 'animate-pulse bg-accent-500'}`} aria-hidden />
      <span className="shrink-0 text-ink-500">Trace</span>
      <span className="min-w-0 truncate font-mono text-[12.5px] font-medium text-ink-900" data-testid="trace-name">
        {trace}
      </span>
      <span className="min-w-0 flex-1 truncate text-ink-500" data-testid="trace-status" aria-live="polite">
        {status}
      </span>
      <button
        type="button"
        data-testid="trace-exit"
        disabled={resetting}
        title="Leave the trace and start a new chat"
        onClick={() => void reset()}
        className="h-6 shrink-0 rounded-md border border-ink-200 bg-white px-2 text-[12.5px] font-medium text-ink-700 hover:border-ink-300 hover:bg-ink-100 disabled:opacity-50"
      >
        Exit trace
      </button>
    </div>
  );
}

function TypingLine() {
  const typing = useUser((s) => s.typing);
  // Chorus is "typing" from the moment the router opens or re-opens a request (request_created,
  // request_amended, request_restarted) until none is active and unsettled: answered, cancelled or failed.
  const working = useUser((s) => inFlight(s.state) > 0);
  const names = typists(typing, working);
  return (
    <div className="flex h-6 shrink-0 items-center gap-1.5 px-6 text-[12px] leading-6 text-ink-500" data-testid="user-typing" aria-live="polite">
      {names.length > 0 && (
        <span className="u-typing-dots" data-testid="user-typing-dots" aria-hidden>
          <span />
          <span />
          <span />
        </span>
      )}
      <span className="min-w-0 truncate">{typingLine(names)}</span>
    </div>
  );
}

function ToastItem({ t }: { t: Toast }) {
  const dismiss = useUser((s) => s.dismissToast);
  const jumpTo = useUser((s) => s.jumpTo);
  // The clock runs only while the tab is visible, so a toast is never spent unseen.
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const arm = () => {
      clearTimeout(timer);
      if (!document.hidden) timer = setTimeout(() => dismiss(t.id), TOAST_MS);
    };
    arm();
    document.addEventListener('visibilitychange', arm);
    return () => {
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', arm);
    };
  }, [t.id, dismiss]);
  return (
    <button
      type="button"
      data-testid="user-toast"
      onClick={() => jumpTo(t.seq, t.host)}
      className="u-toast flex w-[340px] items-start gap-2.5 rounded-xl border border-ink-200 bg-white p-3 text-left shadow-lg hover:border-ink-300"
    >
      <Avatar name={t.sender} isAgent={t.isAgent} size={32} />
      <span className="min-w-0 flex-1">
        <span className="block text-[13.5px] font-bold leading-5 text-ink-900">{t.title}</span>
        <span className="block truncate text-[13px] leading-5 text-ink-600">{t.body}</span>
      </span>
    </button>
  );
}

function Toasts() {
  const toasts = useUser((s) => s.toasts);
  return (
    <div className="pointer-events-none fixed right-5 top-[64px] z-50 flex flex-col gap-2" data-testid="user-toasts">
      {toasts.map((t) => (
        <div key={t.id} className="pointer-events-auto">
          <ToastItem t={t} />
        </div>
      ))}
    </div>
  );
}

export default function UserApp() {
  const boot = useUser((s) => s.boot);
  const chatId = useUser((s) => s.chatId);
  useEffect(() => {
    void boot();
  }, [boot]);
  // Escape closes the right-hand panel opened last, unless something (the mention menu) used the key.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !e.defaultPrevented) useUser.getState().closeTopPanel();
    };
    const onResize = () => useUser.getState().fitPanels();
    onResize();
    document.addEventListener('keydown', onKey);
    window.addEventListener('resize', onResize);
    return () => {
      document.removeEventListener('keydown', onKey);
      window.removeEventListener('resize', onResize);
    };
  }, []);
  return (
    <div className="flex h-full min-w-[960px] bg-white" data-testid="user-view">
      <Sidebar />
      <main className="flex min-w-0 flex-1 flex-col">
        <Header />
        <Banners />
        {/* Keyed by chat: a reset starts the list (scroll, read timers, toasts) from scratch. */}
        <MessageList key={chatId ?? 'none'} />
        <TypingLine />
        <TraceBanner />
        <UserComposer />
      </main>
      <ThreadPane />
      <ActivityPanel />
      <Toasts />
    </div>
  );
}
