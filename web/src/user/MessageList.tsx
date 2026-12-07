// The channel's message list: Slack-style rows, inline reply threads, unread
// highlights, the "New messages" pill, and the decision of when to toast.
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ASSISTANT_NAME, MentionText } from '../components/Mentions';
import { chatThreads } from '../state/reducer';
import type { Message } from '../state/types.gen';
import { AppBadge, Avatar, displayName, ThreadIcon } from './bits';
import { attention, clock, firstLine, groupRows, ME, newReplyCount, replyCount, threadUnread, titleFor, toastText, unreadOf } from './logic';
import { useUser } from './store';
import { CHANNEL } from './UserComposer';

/** An unread item counts as read once it has been on screen this long. */
const READ_AFTER_MS = 4000;
/** Only events this recent can toast; the backlog replayed on reload never does. */
const FRESH_MS = 15000;
const AT_BOTTOM_PX = 48;

function inView(node: Element, scroller: Element): boolean {
  const r = node.getBoundingClientRect();
  const s = scroller.getBoundingClientRect();
  return r.height > 0 && r.bottom > s.top + 12 && r.top < s.bottom - 12;
}

function Tags({ m }: { m: Message }) {
  if (m.reply_kind === 'correction') return <span data-testid="user-updated" className="text-[12px] text-ink-400">(updated)</span>;
  if (m.reply_kind === 'failure') return <span className="text-[12px] text-ink-400">couldn't finish</span>;
  if (m.reply_kind === 'cancel_ack') return <span className="text-[12px] text-ink-400">cancelled</span>;
  return null;
}

function Quote({ parent }: { parent: Message }) {
  return (
    <div className="flex min-w-0 items-baseline gap-1.5 text-[13px] leading-5 text-ink-500">
      <span className="shrink-0">replied to</span>
      <span className="shrink-0 font-semibold text-ink-600">{displayName(parent.sender, parent.is_agent)}</span>
      <span className="truncate">
        <MentionText text={firstLine(parent.text, 140)} />
      </span>
    </div>
  );
}

function Actions({ onReply }: { onReply: () => void }) {
  return (
    <div className="absolute -top-3.5 right-5 z-10 hidden rounded-lg border border-ink-200 bg-white p-0.5 shadow-sm group-hover/row:flex">
      <button
        type="button"
        data-testid="user-reply-action"
        onClick={onReply}
        className="flex h-7 items-center gap-1.5 rounded-md px-2 text-[12px] font-medium text-ink-600 hover:bg-ink-100 hover:text-ink-900"
      >
        <ThreadIcon />
        Reply in thread
      </button>
    </div>
  );
}

function Row({
  m,
  head,
  time,
  parent,
  highlight,
  flash,
  inThread,
  onReply,
  children,
}: {
  m: Message;
  head: boolean;
  time: number;
  parent?: Message;
  highlight: boolean;
  flash: boolean;
  inThread?: boolean;
  onReply: () => void;
  children?: React.ReactNode;
}) {
  const muted = m.reply_kind === 'cancel_ack' || m.reply_kind === 'failure';
  const name = displayName(m.sender, m.is_agent);
  const size = inThread ? 24 : 36;
  return (
    <div
      data-testid="user-msg"
      data-seq={m.seq}
      data-sender={name}
      data-head={head || undefined}
      data-highlight={highlight || undefined}
      className={`group/row relative flex gap-2 ${inThread ? 'rounded-md py-1 pl-2 pr-3' : `px-5 ${head ? 'mt-1.5 pb-0.5 pt-1.5' : 'py-0.5'}`} ${
        highlight ? 'u-highlight' : 'hover:bg-ink-50'
      } ${flash ? 'u-flash' : ''}`}
    >
      <div className={`shrink-0 ${muted ? 'opacity-50' : ''}`} style={{ width: size }}>
        {head ? (
          <div className={inThread ? 'pt-px' : 'pt-0.5'}>
            <Avatar name={m.sender} isAgent={m.is_agent} size={size} />
          </div>
        ) : (
          <span className="block select-none text-right text-[11px] leading-[22px] text-ink-400 opacity-0 group-hover/row:opacity-100">
            {clock(time).replace(/\s?[AP]M$/, '')}
          </span>
        )}
      </div>
      <div className="min-w-0 flex-1">
        {head && (
          <div className="flex h-[22px] items-baseline gap-2">
            <span className={`font-bold text-ink-900 ${inThread ? 'text-[14px]' : 'text-[15px]'} ${muted ? 'opacity-60' : ''}`}>{name}</span>
            {m.is_agent && (
              <span className="self-center">
                <AppBadge />
              </span>
            )}
            <time className="text-[12px] text-ink-400" data-testid="user-msg-time">
              {clock(time)}
            </time>
            <Tags m={m} />
          </div>
        )}
        {parent && <Quote parent={parent} />}
        <div className={`whitespace-pre-wrap break-words text-[15px] leading-[22px] ${muted ? 'italic text-ink-400' : 'text-ink-800'}`}>
          <MentionText text={m.text} />
          {!head && <Tags m={m} />}
        </div>
        {children}
      </div>
      <Actions onReply={onReply} />
    </div>
  );
}

function ThreadToggle({
  host,
  count,
  unread,
  lastAt,
  open,
  onToggle,
}: {
  host: number;
  count: number;
  unread: number;
  lastAt: number;
  open: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      data-testid="user-thread-toggle"
      data-thread-toggle={host}
      data-unread={unread || undefined}
      aria-expanded={open}
      onClick={onToggle}
      className="group/thread -ml-1.5 mt-1 flex h-8 max-w-full items-center gap-2 rounded-lg border border-transparent pl-1.5 pr-2.5 text-left hover:border-ink-200 hover:bg-white"
    >
      <span className="flex shrink-0" title={`${ASSISTANT_NAME} replied`}>
        <Avatar name={ASSISTANT_NAME} isAgent size={22} />
      </span>
      {unread > 0 && <span data-testid="user-unread-dot" className="h-2 w-2 shrink-0 rounded-full bg-accent-500" />}
      <span className={`shrink-0 text-[13px] text-accent-600 group-hover/thread:underline ${unread > 0 ? 'font-bold' : 'font-semibold'}`}>
        {unread > 0 && unread === count ? newReplyCount(unread) : replyCount(count)}
      </span>
      {unread > 0 && unread < count && <span className="shrink-0 text-[13px] font-bold text-ink-900">{newReplyCount(unread)}</span>}
      <span className="truncate text-[12.5px] text-ink-400">
        <span className="group-hover/thread:hidden">Last reply at {clock(lastAt)}</span>
        <span className="hidden group-hover/thread:inline">{open ? 'Hide thread' : 'View thread'}</span>
      </span>
      <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden className={`shrink-0 text-ink-400 transition-transform ${open ? 'rotate-90' : ''}`}>
        <path d="M3 1.5 L7 5 L3 8.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </button>
  );
}

const SUGGESTIONS = ['@Chorus what is the BTC price?', '@Chorus compare funding rates for ETH and SOL', '@Chorus open interest for DOGE'];

function Intro({ empty }: { empty: boolean }) {
  const suggest = useUser((s) => s.suggest);
  return (
    <div className="px-5 pb-4 pt-10" data-testid="user-intro">
      <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-ink-100 text-[24px] font-semibold text-ink-500">#</div>
      <h2 className="mt-3 text-[22px] font-bold leading-7 tracking-tight text-ink-900">This is the very beginning of #{CHANNEL}</h2>
      <p className="mt-1 max-w-[640px] text-[15px] leading-[22px] text-ink-600">
        Ask <span className="mention">@Chorus</span> for prices, funding rates and open interest for BTC, ETH, SOL, AVAX and DOGE. Mention{' '}
        <span className="mention">@Chorus</span> or just ask.
      </p>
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
  const st = useUser((s) => s.state);
  const ts = useUser((s) => s.ts);
  const read = useUser((s) => s.read);
  const open = useUser((s) => s.open);
  const jump = useUser((s) => s.jump);
  const toggleThread = useUser((s) => s.toggleThread);
  const setReplyTo = useUser((s) => s.setReplyTo);
  const markRead = useUser((s) => s.markRead);
  const pushToast = useUser((s) => s.pushToast);

  const threads = useMemo(() => chatThreads(st), [st.requests, st.messages]); // eslint-disable-line react-hooks/exhaustive-deps
  const timeOf = useCallback((seq: number) => ts[seq] ?? (st.messages[seq]?.t ?? 0) * 1000, [ts, st.messages]);
  const rows = useMemo(() => groupRows(st, threads, timeOf), [st, threads, timeOf]);
  const items = useMemo(() => attention(st, threads), [st, threads]);
  const unread = useMemo(() => unreadOf(items, read), [items, read]);
  const unreadSeqs = useMemo(() => new Set(unread.map((a) => a.seq)), [unread]);
  const perThread = useMemo(() => threadUnread(unread), [unread]);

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

  const last = st.seqs.length ? st.seqs[st.seqs.length - 1] : 0;
  useLayoutEffect(() => {
    if (!last) return;
    const m = st.messages[last];
    const mine = !m.is_agent && m.sender === ME;
    if (atBottom.current || mine) toBottom();
    else setBelow(true);
  }, [last]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---- read marks: an unread item on screen in a visible tab becomes read after a moment ----
  const unreadRef = useRef(unread);
  unreadRef.current = unread;
  const timers = useRef(new Map<number, ReturnType<typeof setTimeout>>());
  const checkSeen = useCallback(() => {
    const el = scroller.current;
    if (!el || document.hidden) return;
    for (const a of unreadRef.current) {
      if (timers.current.has(a.seq)) continue;
      const node = el.querySelector(`[data-seq="${a.seq}"]`);
      if (!node || !inView(node, el)) continue;
      timers.current.set(
        a.seq,
        setTimeout(() => {
          timers.current.delete(a.seq);
          markRead([a.seq]);
        }, READ_AFTER_MS),
      );
    }
  }, [markRead]);
  useEffect(() => checkSeen(), [checkSeen, unread, open]);
  useEffect(() => {
    const pending = timers.current;
    return () => pending.forEach((t) => clearTimeout(t));
  }, []);

  // ---- tab title: unread count while the tab is hidden ----
  const [hidden, setHidden] = useState(() => document.hidden);
  useEffect(() => {
    const onVis = () => {
      setHidden(document.hidden);
      checkSeen();
    };
    document.addEventListener('visibilitychange', onVis);
    return () => document.removeEventListener('visibilitychange', onVis);
  }, [checkSeen]);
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
      // A reply inside a collapsed thread is "visible" through its thread toggle.
      const anchor = el?.querySelector(`[data-seq="${a.seq}"]`) ?? (a.host !== null ? el?.querySelector(`[data-thread-toggle="${a.host}"]`) : null);
      if (!document.hidden && el && anchor && inView(anchor, el)) continue;
      const m = st.messages[a.seq];
      pushToast({ seq: a.seq, host: a.host, sender: m.sender, isAgent: m.is_agent, ...toastText(m, a.kind) });
    }
  }, [items]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---- jump (toast click): the thread is already opened by the store ----
  useEffect(() => {
    if (!jump) return;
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

  const onToggle = (host: number) => {
    const opening = !open[host];
    toggleThread(host);
    if (!opening) return;
    // Keep a thread opened near the bottom edge in view.
    requestAnimationFrame(() => {
      scroller.current?.querySelector(`[data-thread="${host}"]`)?.scrollIntoView?.({ block: 'nearest', behavior: 'smooth' });
    });
  };

  return (
    <div className="relative min-h-0 flex-1">
      <div ref={scroller} onScroll={onScroll} className="scroll-thin h-full overflow-y-auto" data-testid="user-messages">
        <div className="flex min-h-full flex-col justify-end pb-2">
          <Intro empty={st.seqs.length === 0} />
          {st.seqs.length > 0 && <div className="mx-5 mb-1 border-t border-ink-200" />}
          {rows.map(({ seq, head }) => {
            const m = st.messages[seq];
            const replies = threads.replies[seq];
            const parent = m.reply_to !== null ? st.messages[m.reply_to] : undefined;
            const isOpen = !!open[seq];
            return (
              <div key={seq}>
                <Row
                  m={m}
                  head={head}
                  time={timeOf(seq)}
                  parent={parent}
                  highlight={unreadSeqs.has(seq)}
                  flash={flash === seq}
                  onReply={() => setReplyTo(seq)}
                >
                  {replies && (
                    <ThreadToggle
                      host={seq}
                      count={replies.length}
                      unread={perThread[seq] ?? 0}
                      lastAt={timeOf(replies[replies.length - 1])}
                      open={isOpen}
                      onToggle={() => onToggle(seq)}
                    />
                  )}
                </Row>
                {replies && isOpen && (
                  <div data-testid="user-thread" data-thread={seq} className="mb-1.5 ml-[4.25rem] mr-5 mt-0.5 border-l-2 border-ink-200 pl-2">
                    {replies.map((r) => {
                      const rm = st.messages[r];
                      // The host message is right above: quote only replies to something else.
                      const rp = rm.reply_to !== null && rm.reply_to !== seq ? st.messages[rm.reply_to] : undefined;
                      return (
                        <Row
                          key={r}
                          m={rm}
                          head
                          inThread
                          time={timeOf(r)}
                          parent={rp && !rp.is_agent ? rp : undefined}
                          highlight={unreadSeqs.has(r)}
                          flash={flash === r}
                          onReply={() => setReplyTo(r)}
                        />
                      );
                    })}
                  </div>
                )}
              </div>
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
