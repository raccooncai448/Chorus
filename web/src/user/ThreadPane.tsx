// Slack's thread pane: the right-hand column that shows one thread (its root
// message, then every reply in order) with a composer of its own.
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { groupThread, ME, replyCount } from './logic';
import { Row, useChat, useSeen } from './rows';
import { useUser } from './store';
import UserComposer, { CHANNEL } from './UserComposer';

const AT_BOTTOM_PX = 48;

export default function ThreadPane() {
  const root = useUser((s) => s.thread);
  const close = useUser((s) => s.closeThread);
  const jump = useUser((s) => s.jump);
  const { st, threads, timeOf, unread, unreadSeqs } = useChat();
  const scroller = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);
  const [flash, setFlash] = useState<number | null>(null);
  const shown = root !== null && !!st.messages[root];
  const replies = (root !== null && threads.replies[root]) || [];
  const last = replies.length ? replies[replies.length - 1] : 0;

  const checkSeen = useSeen(scroller, unread, root);

  // Escape closes the pane, unless something inside (the mention menu) used the key.
  useEffect(() => {
    if (!shown) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !e.defaultPrevented) close();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [shown, close]);

  // Open at the newest reply; afterwards follow the bottom only when already there.
  useLayoutEffect(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
    atBottom.current = true;
  }, [root]);
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el || !last) return;
    const m = st.messages[last];
    if (atBottom.current || (!m.is_agent && m.sender === ME)) el.scrollTop = el.scrollHeight;
  }, [last]); // eslint-disable-line react-hooks/exhaustive-deps

  // A toast click lands on the message it was about.
  useEffect(() => {
    if (!jump || jump.host === null || jump.host !== root) return;
    const node = scroller.current?.querySelector(`[data-seq="${jump.seq}"]`);
    if (!node) return;
    node.scrollIntoView?.({ block: 'center' });
    setFlash(jump.seq);
    const t = setTimeout(() => setFlash(null), 1700);
    return () => clearTimeout(t);
  }, [jump, root]);

  if (!shown || root === null) return null;
  const rootMsg = st.messages[root];
  const rows = groupThread(st, replies, timeOf);

  return (
    <aside
      className="flex w-[38%] min-w-[340px] max-w-[620px] shrink-0 flex-col border-l border-ink-200 bg-white"
      data-testid="user-thread-pane"
      data-thread={root}
      aria-label="Thread"
    >
      <header className="flex h-[52px] shrink-0 items-center gap-2 border-b border-ink-200 pl-4 pr-2.5">
        <h2 className="text-[17px] font-bold tracking-tight text-ink-900">Thread</h2>
        <span className="truncate text-[13px] text-ink-500"># {CHANNEL}</span>
        <button
          type="button"
          data-testid="user-thread-close"
          aria-label="Close thread"
          title="Close"
          onClick={close}
          className="ml-auto flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-ink-500 hover:bg-ink-100 hover:text-ink-900"
        >
          <svg width="14" height="14" viewBox="0 0 14 14" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden>
            <path d="M2.5 2.5l9 9M11.5 2.5l-9 9" />
          </svg>
        </button>
      </header>
      <div
        ref={scroller}
        onScroll={() => {
          const el = scroller.current;
          if (el) atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < AT_BOTTOM_PX;
          checkSeen();
        }}
        className="scroll-thin min-h-0 flex-1 overflow-y-auto pb-3 pt-1.5"
        data-testid="user-thread"
      >
        <Row m={rootMsg} head pane time={timeOf(root)} highlight={unreadSeqs.has(root)} flash={flash === root} />
        {replies.length > 0 && (
          <div className="flex items-center gap-3 pb-0.5 pl-4 pt-3 text-[13px] text-ink-500" data-testid="user-thread-count">
            <span className="shrink-0">{replyCount(replies.length)}</span>
            <span className="h-px flex-1 bg-ink-200" />
          </div>
        )}
        {rows.map(({ seq, head }) => (
          <Row key={seq} m={st.messages[seq]} head={head} pane time={timeOf(seq)} highlight={unreadSeqs.has(seq)} flash={flash === seq} />
        ))}
      </div>
      <UserComposer thread={root} />
    </aside>
  );
}
