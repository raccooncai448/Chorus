// What the channel list and the thread pane share: the Slack-style message row,
// the derived unread state, and the rule that an unread item becomes read once seen.
import { useCallback, useEffect, useMemo, useRef, type RefObject } from 'react';
import { MentionText } from '../components/Mentions';
import { chatThreads } from '../state/reducer';
import type { Message } from '../state/types.gen';
import { AppBadge, Avatar, displayName, ThreadIcon } from './bits';
import { attention, clock, threadUnread, unreadOf } from './logic';
import { useUser } from './store';

/** An unread item counts as read once it has been on screen this long. */
export const READ_AFTER_MS = 4000;

export function inView(node: Element, scroller: Element): boolean {
  const r = node.getBoundingClientRect();
  const s = scroller.getBoundingClientRect();
  return r.height > 0 && r.bottom > s.top + 12 && r.top < s.bottom - 12;
}

/** The chat as the user view needs it: threads, wall-clock times, and what is still unread. */
export function useChat() {
  const st = useUser((s) => s.state);
  const ts = useUser((s) => s.ts);
  const read = useUser((s) => s.read);
  const threads = useMemo(() => chatThreads(st), [st.requests, st.messages]); // eslint-disable-line react-hooks/exhaustive-deps
  const timeOf = useCallback((seq: number) => ts[seq] ?? (st.messages[seq]?.t ?? 0) * 1000, [ts, st.messages]);
  const items = useMemo(() => attention(st, threads), [st, threads]);
  const unread = useMemo(() => unreadOf(items, read), [items, read]);
  const unreadSeqs = useMemo(() => new Set(unread.map((a) => a.seq)), [unread]);
  const perThread = useMemo(() => threadUnread(unread), [unread]);
  return { st, ts, read, threads, timeOf, items, unread, unreadSeqs, perThread };
}

/**
 * Read marks: an unread item that is on screen inside `scroller`, in a visible tab,
 * becomes read after a moment. Returns the check to run on scroll.
 */
export function useSeen(scroller: RefObject<HTMLElement | null>, unread: { seq: number }[], dep?: unknown) {
  const markRead = useUser((s) => s.markRead);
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
  }, [markRead, scroller]);
  useEffect(() => checkSeen(), [checkSeen, unread, dep]);
  useEffect(() => {
    document.addEventListener('visibilitychange', checkSeen);
    return () => document.removeEventListener('visibilitychange', checkSeen);
  }, [checkSeen]);
  useEffect(() => {
    const pending = timers.current;
    return () => pending.forEach((t) => clearTimeout(t));
  }, []);
  return checkSeen;
}

function Tags({ m }: { m: Message }) {
  if (m.reply_kind === 'correction') return <span data-testid="user-updated" className="text-[12px] text-ink-400">(updated)</span>;
  if (m.reply_kind === 'failure') return <span className="text-[12px] text-ink-400">couldn't finish</span>;
  if (m.reply_kind === 'cancel_ack') return <span className="text-[12px] text-ink-400">cancelled</span>;
  return null;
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

export function Row({
  m,
  head,
  time,
  above,
  highlight,
  flash,
  pane,
  onReply,
  children,
}: {
  m: Message;
  /** True when the row shows avatar, name and time; false when it tucks under the row above. */
  head: boolean;
  time: number;
  /** A line above the name, e.g. "replied to a thread: …". */
  above?: React.ReactNode;
  highlight: boolean;
  flash: boolean;
  /** Inside the thread pane: narrower gutters, no "Reply in thread" action. */
  pane?: boolean;
  onReply?: () => void;
  children?: React.ReactNode;
}) {
  const muted = m.reply_kind === 'cancel_ack' || m.reply_kind === 'failure';
  const name = displayName(m.sender, m.is_agent);
  const size = 36;
  return (
    <div
      data-testid="user-msg"
      data-seq={m.seq}
      data-sender={name}
      data-head={head || undefined}
      data-highlight={highlight || undefined}
      className={`group/row relative flex gap-2 ${pane ? 'px-4' : 'px-5'} ${head ? 'mt-1.5 pb-0.5 pt-1.5' : 'py-0.5'} ${
        highlight ? 'u-highlight' : 'hover:bg-ink-50'
      } ${flash ? 'u-flash' : ''}`}
    >
      <div className={`shrink-0 ${muted ? 'opacity-50' : ''}`} style={{ width: size }}>
        {head ? (
          <div className={above ? 'pt-[22px]' : 'pt-0.5'}>
            <Avatar name={m.sender} isAgent={m.is_agent} size={size} />
          </div>
        ) : (
          <span className="block select-none text-right text-[11px] leading-[22px] text-ink-400 opacity-0 group-hover/row:opacity-100">
            {clock(time).replace(/\s?[AP]M$/, '')}
          </span>
        )}
      </div>
      <div className="min-w-0 flex-1">
        {above}
        {head && (
          <div className="flex h-[22px] items-baseline gap-2">
            <span className={`text-[15px] font-bold text-ink-900 ${muted ? 'opacity-60' : ''}`}>{name}</span>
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
        <div className={`whitespace-pre-wrap break-words text-[15px] leading-[22px] ${muted ? 'italic text-ink-400' : 'text-ink-800'}`}>
          <MentionText text={m.text} />
          {!head && <Tags m={m} />}
        </div>
        {children}
      </div>
      {onReply && <Actions onReply={onReply} />}
    </div>
  );
}
