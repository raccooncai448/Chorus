// The channel's message list: Slack-style rows, reply bars that open the thread
// pane, unread highlights, the "New messages" pill, and the decision of when to toast.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { Message } from '../state/types.gen';
import { Avatar } from './bits';
import { clock, firstLine, groupRows, ME, participants, replyCount, titleFor, toastText } from './logic';
import { inView, Row, useChat, useSeen } from './rows';
import { useUser } from './store';
import { CHANNEL } from './UserComposer';

/** Only events this recent can toast; the backlog replayed on reload never does. */
const FRESH_MS = 15000;
const AT_BOTTOM_PX = 48;

/** Slack's line above a thread reply that was also sent to the channel. */
function BroadcastLine({ root, onOpen }: { root: Message; onOpen: () => void }) {
  return (
    <button
      type="button"
      data-testid="user-broadcast-line"
      onClick={onOpen}
      title="Open thread"
      className="group/bl flex h-[22px] max-w-full items-baseline gap-1 text-left text-[13px] text-ink-500"
    >
      <span className="shrink-0">replied to a thread:</span>
      <span className="truncate font-medium text-accent-600 group-hover/bl:underline">{firstLine(root.text, 60)}</span>
    </button>
  );
}

/** Slack's reply bar under a thread's root: who replied, how many replies, when the last one came. */
function ReplyBar({
  root,
  who,
  count,
  unread,
  lastAt,
  active,
  onOpen,
}: {
  root: number;
  who: { name: string; isAgent: boolean }[];
  count: number;
  unread: number;
  lastAt: number;
  active: boolean;
  onOpen: () => void;
}) {
  return (
    <button
      type="button"
      data-testid="user-thread-toggle"
      data-thread-toggle={root}
      data-unread={unread || undefined}
      data-active={active || undefined}
      aria-expanded={active}
      onClick={onOpen}
      className={`group/thread -ml-1.5 mt-1 flex h-8 w-full max-w-[600px] items-center gap-2 rounded-lg border pl-1.5 pr-2.5 text-left hover:border-ink-200 hover:bg-white ${
        active ? 'border-ink-200 bg-white' : 'border-transparent'
      }`}
    >
      <span className="flex shrink-0 gap-1" data-testid="user-thread-avatars">
        {who.map((p) => (
          <span key={`${p.isAgent}:${p.name}`} className="flex" title={p.name} data-name={p.name}>
            <Avatar name={p.name} isAgent={p.isAgent} size={24} />
          </span>
        ))}
      </span>
      {unread > 0 && <span data-testid="user-unread-dot" className="h-2 w-2 shrink-0 rounded-full bg-accent-500" />}
      <span className={`shrink-0 text-[13px] text-accent-600 group-hover/thread:underline ${unread > 0 ? 'font-bold' : 'font-semibold'}`}>{replyCount(count)}</span>
      <span className={`min-w-0 flex-1 truncate text-[13px] ${unread > 0 ? 'font-semibold text-ink-800' : 'text-ink-500'}`}>
        <span className="group-hover/thread:hidden">Last reply {clock(lastAt)}</span>
        <span className="hidden group-hover/thread:inline">View thread</span>
      </span>
      <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden className="hidden shrink-0 text-ink-400 group-hover/thread:block">
        <path d="M3 1.5 L7 5 L3 8.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </button>
  );
}

const SUGGESTIONS = ['@Chorus what is the BTC price?', '@Chorus compare ETH and SOL over the last 30 days', '@Chorus how has NVDA done this month?'];

function Intro({ empty }: { empty: boolean }) {
  const suggest = useUser((s) => s.suggest);
  const marketData = useUser((s) => s.config?.market_data);
  const dataNote = marketData === 'simulated' ? 'Market data is simulated (no data key)' : marketData === 'none' ? 'No market-data key configured' : null;
  return (
    <div className="px-5 pb-4 pt-10" data-testid="user-intro">
      <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-ink-100 text-[24px] font-semibold text-ink-500">#</div>
      <h2 className="mt-3 text-[22px] font-bold leading-7 tracking-tight text-ink-900">This is the very beginning of #{CHANNEL}</h2>
      <p className="mt-1 max-w-[640px] text-[15px] leading-[22px] text-ink-600">
        Ask <span className="mention">@Chorus</span> about prices, price history, performance and news for crypto and US stocks. Mention{' '}
        <span className="mention">@Chorus</span> or just ask.
      </p>
      {dataNote && (
        <p className="mt-1 text-[12px] leading-5 text-ink-400" data-testid="user-data-note">
          {dataNote}
        </p>
      )}
      {empty && (
        <div className="mt-4 flex flex-wrap gap-2">
          {SUGGESTIONS.map((s) => (
            <button
              key={s}
              type="button"
              data-testid="user-suggestion"
              onClick={() => suggest(s)}
              className="h-8 rounded-full border border-ink-200 bg-white px-3 text-[13px] text-ink-700 hover:border-ink-300 hover:bg-ink-50"
            >
              {s}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export default function MessageList() {
  const { st, ts, read, threads, timeOf, items, unread, unreadSeqs, perThread } = useChat();
  const pane = useUser((s) => s.thread);
  const jump = useUser((s) => s.jump);
  const openThread = useUser((s) => s.openThread);
  const pushToast = useUser((s) => s.pushToast);
  const rows = groupRows(st, threads, timeOf);

  const scroller = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);
  const [below, setBelow] = useState(false);
  const [flash, setFlash] = useState<number | null>(null);

  // ---- scrolling: follow the bottom only when already there ----
  const toBottom = useCallback(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
    atBottom.current = true;
    setBelow(false);
  }, []);

  // Only what lands in the channel moves it: a reply that stays in its thread does not.
  const last = threads.main.length ? threads.main[threads.main.length - 1] : 0;
  useLayoutEffect(() => {
    if (!last) return;
    const m = st.messages[last];
    const mine = !m.is_agent && m.sender === ME;
    if (atBottom.current || mine) toBottom();
    else setBelow(true);
  }, [last]); // eslint-disable-line react-hooks/exhaustive-deps
  // A first reply adds a reply bar under its root: keep the bottom in view.
  const bars = Object.keys(threads.replies).length;
  useLayoutEffect(() => {
    if (atBottom.current) toBottom();
  }, [bars, pane === null]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---- read marks: an unread item on screen in a visible tab becomes read after a moment ----
  const checkSeen = useSeen(scroller, unread);

  // ---- tab title: unread count while the tab is hidden ----
  const [hidden, setHidden] = useState(() => document.hidden);
  useEffect(() => {
    const onVis = () => setHidden(document.hidden);
    document.addEventListener('visibilitychange', onVis);
    return () => document.removeEventListener('visibilitychange', onVis);
  }, []);
  useEffect(() => {
    document.title = titleFor(unread.length, hidden);
    return () => {
      document.title = titleFor(0, false);
    };
  }, [unread.length, hidden]);

  // ---- toasts: only for fresh items the person cannot currently see ----
  const announced = useRef(new Set<number>());
  useEffect(() => {
    const el = scroller.current;
    for (const a of items) {
      if (announced.current.has(a.seq)) continue;
      announced.current.add(a.seq);
      const at = ts[a.seq];
      if (read[a.seq] || at === undefined || Date.now() - at > FRESH_MS) continue;
      if (!document.hidden) {
        // A thread reply is "visible" in its open thread pane, or through its root's reply bar.
        if (a.host !== null && a.host === useUser.getState().thread) continue;
        const anchor = el?.querySelector(`[data-seq="${a.seq}"]`) ?? (a.host !== null ? el?.querySelector(`[data-thread-toggle="${a.host}"]`) : null);
        if (el && anchor && inView(anchor, el)) continue;
      }
      const m = st.messages[a.seq];
      pushToast({ seq: a.seq, host: a.host, sender: m.sender, isAgent: m.is_agent, ...toastText(m, a.kind) });
    }
  }, [items]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---- jump (toast click): a thread reply is shown by the thread pane, a channel message here ----
  useEffect(() => {
    if (!jump || jump.host !== null) return;
    const node = scroller.current?.querySelector(`[data-seq="${jump.seq}"]`);
    if (!node) return;
    node.scrollIntoView?.({ block: 'center', behavior: 'smooth' });
    setFlash(jump.seq);
    const t = setTimeout(() => setFlash(null), 1700);
    return () => clearTimeout(t);
  }, [jump]);

  const onScroll = () => {
    const el = scroller.current;
    if (!el) return;
    atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < AT_BOTTOM_PX;
    if (atBottom.current) setBelow(false);
    checkSeen();
  };

  return (
    <div className="relative min-h-0 flex-1">
      <div ref={scroller} onScroll={onScroll} className="scroll-thin h-full overflow-y-auto" data-testid="user-messages">
        <div className="flex min-h-full flex-col justify-end pb-2">
          <Intro empty={st.seqs.length === 0} />
          {st.seqs.length > 0 && <div className="mx-5 mb-1 border-t border-ink-200" />}
          {rows.map(({ seq, head }) => {
            const m = st.messages[seq];
            // A thread reply that was also sent to the channel points back at its thread.
            const root = threads.rootOf[seq];
            const rootMsg = root !== undefined ? st.messages[root] : undefined;
            const replies = root === undefined ? threads.replies[seq] : undefined;
            const thread = root ?? seq;
            return (
              <Row
                key={seq}
                m={m}
                head={head}
                time={timeOf(seq)}
                above={rootMsg && <BroadcastLine root={rootMsg} onOpen={() => openThread(thread)} />}
                highlight={unreadSeqs.has(seq)}
                flash={flash === seq}
                onReply={() => openThread(thread)}
              >
                {replies && (
                  <ReplyBar
                    root={seq}
                    who={participants(st, replies)}
                    count={replies.length}
                    unread={perThread[seq] ?? 0}
                    lastAt={timeOf(replies[replies.length - 1])}
                    active={pane === seq}
                    onOpen={() => openThread(seq)}
                  />
                )}
              </Row>
            );
          })}
        </div>
      </div>
      {below && (
        <button
          type="button"
          data-testid="user-new-pill"
          onClick={toBottom}
          className="absolute bottom-3 left-1/2 flex h-8 -translate-x-1/2 items-center gap-1.5 rounded-full bg-accent-600 px-3.5 text-[13px] font-semibold text-white shadow-md hover:bg-accent-700"
        >
          <span aria-hidden>↓</span> New messages
        </button>
      )}
    </div>
  );
}
