import { useEffect, useMemo, useRef, useState } from 'react';
import { chatThreads, messageRequests } from '../state/reducer';
import { badgeOf, isReplay, threadOpen, useStore, viewState } from '../state/store';
import type { Message } from '../state/types.gen';
import Composer from './Composer';
import { ASSISTANT_NAME, MentionText } from './Mentions';
import { clip, personaColour, rel } from './ui';

function ModeBadge() {
  const kind = useStore((s) => badgeOf(s).kind);
  const detail = useStore((s) => badgeOf(s).detail);
  const style =
    kind === 'LIVE'
      ? 'bg-accent-600 text-white'
      : kind === 'REPLAY'
        ? 'bg-white text-ink-700 ring-1 ring-inset ring-ink-300'
        : 'bg-ink-800 text-white';
  return (
    <span data-testid="mode-badge" data-mode={kind} className={`inline-flex h-6 items-center gap-1.5 rounded px-2 text-[0.72rem] font-semibold tracking-[0.08em] ${style}`}>
      {kind}
      {detail && <span className="font-mono text-[0.72rem] font-normal tracking-normal opacity-80">{detail}</span>}
    </span>
  );
}

function ConnPill() {
  const conn = useStore((s) => s.conn);
  const tab = useStore((s) => s.tab);
  if (tab !== 'live' || conn !== 'reconnecting') return null;
  return (
    <span data-testid="conn-pill" className="inline-flex h-6 items-center gap-1.5 rounded-full bg-ink-100 px-2.5 text-[0.76rem] font-medium text-ink-600">
      <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-ink-500" />
      reconnecting
    </span>
  );
}

/** Slack's line above a thread reply that was also sent to the channel. */
function BroadcastLine({ root, onOpen }: { root: Message; onOpen: () => void }) {
  return (
    <button
      type="button"
      data-testid="broadcast-line"
      onClick={(e) => {
        e.stopPropagation();
        onOpen();
      }}
      className="mb-0.5 flex max-w-full items-baseline gap-1 text-left text-[0.78rem] leading-5 text-ink-500 hover:text-ink-800"
    >
      <span className="shrink-0">replied to a thread:</span>
      <span className="truncate font-medium text-accent-700 hover:underline">{clip(root.text.split('\n')[0], 60)}</span>
    </button>
  );
}

function Avatar({ m, small }: { m: Message; small?: boolean }) {
  if (m.is_agent) {
    return (
      <div
        className={`flex shrink-0 items-center justify-center rounded-md bg-accent-600 font-semibold text-white ${
          small ? 'h-6 w-6 text-[0.66rem]' : 'h-7 w-7 text-[0.72rem]'
        }`}
      >
        Ch
      </div>
    );
  }
  return (
    <div
      className={`flex shrink-0 items-center justify-center rounded-full font-semibold text-white ${small ? 'h-6 w-6 text-[0.7rem]' : 'h-7 w-7 text-[0.78rem]'}`}
      style={{ background: personaColour(m.sender) }}
    >
      {m.sender.slice(0, 1).toUpperCase()}
    </div>
  );
}

function Quote({ parent }: { parent: Message | undefined }) {
  if (!parent) return null;
  const colour = parent.is_agent ? undefined : personaColour(parent.sender);
  return (
    <div className="mb-0.5 flex min-w-0 items-baseline gap-1.5 border-l-2 border-ink-200 pl-2 text-[0.8rem] leading-5 text-ink-500">
      <span className={`shrink-0 font-medium ${parent.is_agent ? 'text-accent-600' : ''}`} style={{ color: colour }}>
        {parent.is_agent ? ASSISTANT_NAME : parent.sender}
      </span>
      <span className="truncate"><MentionText text={parent.text} /></span>
    </div>
  );
}

/** The Slack-style line under a thread's root message: who replied, reply count, time of the last reply. */
function ThreadToggle({ count, who, lastT, t0, open, onToggle }: { count: number; who: Message[]; lastT: number; t0: number | null; open: boolean; onToggle: () => void }) {
  // Flash the counter when a reply lands after the toggle was first shown.
  const seen = useRef(count);
  const [bump, setBump] = useState(0);
  useEffect(() => {
    if (count > seen.current) setBump((b) => b + 1);
    seen.current = count;
  }, [count]);
  return (
    <button
      type="button"
      data-testid="thread-toggle"
      data-count={count}
      data-open={open || undefined}
      aria-expanded={open}
      onClick={(e) => {
        e.stopPropagation();
        onToggle();
      }}
      className="group/thread -ml-1 mt-1 flex h-7 max-w-full items-center gap-2 rounded-md border border-transparent pl-1 pr-2 text-left hover:border-ink-200 hover:bg-white"
    >
      <span className="flex shrink-0 -space-x-1">
        {who.map((m) =>
          m.is_agent ? (
            <span key="chorus" className="flex h-5 w-5 items-center justify-center rounded bg-accent-600 text-[0.6rem] font-semibold text-white ring-1 ring-white" title={`${ASSISTANT_NAME} replied`}>Ch</span>
          ) : (
            <span key={m.sender} className="flex h-5 w-5 items-center justify-center rounded-full text-[0.62rem] font-semibold text-white ring-1 ring-white" style={{ background: personaColour(m.sender) }} title={`${m.sender} replied`}>
              {m.sender.slice(0, 1).toUpperCase()}
            </span>
          ),
        )}
      </span>
      <span key={bump} className={`rounded px-0.5 text-[0.82rem] font-semibold text-accent-700 group-hover/thread:underline ${bump ? 'thread-bump' : ''}`}>
        {count === 1 ? '1 reply' : `${count} replies`}
      </span>
      <span className="truncate text-[0.76rem] text-ink-400">
        Last reply at <span className="font-mono">{rel(lastT, t0)}</span>
      </span>
      <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden className={`shrink-0 text-ink-400 transition-transform ${open ? 'rotate-90' : ''}`}>
        <path d="M3 1.5 L7 5 L3 8.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </button>
  );
}

function Row({
  m,
  parent,
  t0,
  label,
  selected,
  selectable,
  replay,
  inThread,
  above,
  onSelect,
  onReply,
  children,
}: {
  m: Message;
  parent: Message | undefined;
  t0: number | null;
  label: string | null;
  selected: boolean;
  selectable: boolean;
  replay: boolean;
  inThread?: boolean;
  above?: React.ReactNode;
  onSelect: () => void;
  onReply: () => void;
  children?: React.ReactNode;
}) {
  const correction = m.reply_kind === 'correction';
  const muted = m.reply_kind === 'cancel_ack' || m.reply_kind === 'failure';
  const tone = selected ? 'border-accent-500 bg-accent-50' : 'border-transparent hover:bg-ink-50';
  return (
    <div
      data-testid={m.is_agent ? 'msg-agent' : 'msg-human'}
      data-seq={m.seq}
      data-kind={m.reply_kind ?? undefined}
      data-selected={selected || undefined}
      onClick={selectable ? onSelect : undefined}
      className={`group relative flex ${
        inThread ? `gap-2 rounded-r-md border-l-2 py-1 pl-2.5 pr-2 ${selected ? tone : 'border-transparent hover:bg-ink-50'}` : `gap-2.5 border-l-[3px] py-1.5 pl-[0.8rem] pr-4 ${tone}`
      } ${selectable ? 'cursor-pointer' : ''}`}
    >
      <div className={`shrink-0 ${muted ? 'opacity-60' : ''}`}>
        <Avatar m={m} small={inThread} />
      </div>
      <div className="min-w-0 flex-1">
        <div className={muted ? 'opacity-60' : ''}>
          {above}
          <div className="flex h-5 items-center gap-2">
            <span
              className={`text-[0.87rem] font-semibold ${m.is_agent ? 'text-accent-700' : ''}`}
              style={m.is_agent ? undefined : { color: personaColour(m.sender) }}
            >
              {m.is_agent ? ASSISTANT_NAME : m.sender}
            </span>
            {m.is_agent && label && (
              <span data-testid="msg-tag" className="tag bg-accent-50 text-accent-700 ring-1 ring-inset ring-accent-200">
                {label}
                {m.version !== null && <span className="ml-1 font-normal">v{m.version}</span>}
              </span>
            )}
            {correction && (
              <span data-testid="correction-badge" className="tag bg-ink-800 font-sans text-[0.68rem] font-semibold uppercase tracking-wider text-white">
                Correction
              </span>
            )}
            {m.reply_kind === 'cancel_ack' && <span className="tag bg-ink-100 font-sans text-ink-500">cancelled</span>}
            {m.reply_kind === 'failure' && <span className="tag bg-red-50 font-sans text-red-700">failed</span>}
            <span className="font-mono text-[0.72rem] text-ink-400">{rel(m.t, t0)}</span>
            {!replay && (
              <button
                type="button"
                data-testid="reply-action"
                onClick={(e) => {
                  e.stopPropagation();
                  onReply();
                }}
                className="ml-auto hidden h-5 items-center rounded px-1.5 text-[0.76rem] font-medium text-ink-500 hover:bg-ink-200 hover:text-ink-800 group-hover:inline-flex"
              >
                Reply
              </button>
            )}
          </div>
          {parent && <Quote parent={parent} />}
          <div className={`whitespace-pre-wrap break-words text-[0.93rem] leading-[1.4] ${muted ? 'italic text-ink-500' : 'text-ink-800'}`}>
            <MentionText text={m.text} />
          </div>
        </div>
        {children}
      </div>
    </div>
  );
}

export default function ChatPanel() {
  const st = useStore(viewState);
  const replay = useStore(isReplay);
  const selected = useStore((s) => s.selected);
  const select = useStore((s) => s.select);
  const setReplyTo = useStore((s) => s.setReplyTo);
  const threadsOpen = useStore((s) => s.threads);
  const toggleThread = useStore((s) => s.toggleThread);
  const openThread = (root: number) => {
    if (!threadOpen(useStore.getState().threads, root)) toggleThread(root);
  };
  const setAllThreads = useStore((s) => s.setAllThreads);
  const scenario = useStore((s) => (s.tab === 'replay' ? s.replay.trace?.scenario : s.live.scenario) ?? null);
  const byMsg = useMemo(() => messageRequests(st), [st.requests, st.messages]); // eslint-disable-line react-hooks/exhaustive-deps
  const threads = useMemo(() => chatThreads(st), [st.requests, st.messages]); // eslint-disable-line react-hooks/exhaustive-deps
  const scroller = useRef<HTMLDivElement>(null);

  const hosts = Object.keys(threads.replies).map(Number);
  const everyOpen = hosts.length > 0 && hosts.every((h) => threadOpen(threadsOpen, h));

  const last = st.seqs.length ? st.seqs[st.seqs.length - 1] : 0;
  useEffect(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [last]);

  /** Up to three distinct people (Chorus counts as one) who replied in a thread, in order. */
  const participants = (replies: number[]) => {
    const seen = new Map<string, Message>();
    for (const r of replies) {
      const m = st.messages[r];
      const key = m.is_agent ? ' chorus' : m.sender;
      if (!seen.has(key)) seen.set(key, m);
    }
    return [...seen.values()].slice(0, 3);
  };

  const row = (seq: number, hostSeq: number | null, extra?: React.ReactNode) => {
    const m = st.messages[seq];
    const rid = byMsg[seq] ?? null;
    // A thread reply that was also sent to the channel: its channel copy names the thread instead of quoting.
    const root = hostSeq === null ? threads.rootOf[seq] : undefined;
    // Inside a thread the root message is right above: no need to quote it again.
    const parent = root === undefined && m.reply_to !== null && m.reply_to !== hostSeq ? st.messages[m.reply_to] : undefined;
    return (
      <Row
        key={seq}
        m={m}
        parent={parent}
        t0={st.t0}
        label={rid ? (st.requests[rid]?.label ?? null) : null}
        selected={rid !== null && rid === selected}
        selectable={rid !== null}
        replay={replay}
        inThread={hostSeq !== null}
        above={root !== undefined && st.messages[root] ? <BroadcastLine root={st.messages[root]} onOpen={() => openThread(root)} /> : undefined}
        onSelect={() => select(rid === selected ? null : rid)}
        onReply={() => setReplyTo(seq)}
      >
        {extra}
      </Row>
    );
  };

  return (
    <section className="flex min-h-0 min-w-0 flex-col border-r border-ink-200 bg-white" data-testid="chat-panel">
      <header className="flex h-[3.25rem] shrink-0 items-center gap-3 border-b border-ink-200 px-4">
        <h1 className="text-[1.07rem] font-semibold tracking-tight text-ink-900">Chorus</h1>
        <span className="truncate text-[0.87rem] text-ink-500">{scenario ? scenario : 'group chat'}</span>
        <div className="ml-auto flex shrink-0 items-center gap-2">
          {hosts.length > 0 && (
            <button
              type="button"
              data-testid="threads-toggle-all"
              data-open={everyOpen || undefined}
              onClick={() => setAllThreads(!everyOpen)}
              className="h-6 whitespace-nowrap rounded px-2 text-[0.76rem] font-medium text-ink-500 hover:bg-ink-100 hover:text-ink-800"
              title={everyOpen ? 'Collapse every reply thread' : 'Expand every reply thread'}
            >
              {everyOpen ? 'Collapse all' : 'Expand all'}
            </button>
          )}
          <ConnPill />
          <a
            href="/chat"
            data-testid="user-view-link"
            className="flex h-6 items-center whitespace-nowrap rounded px-2 text-[0.76rem] font-medium text-ink-500 hover:bg-ink-100 hover:text-ink-800"
            title="Open the Slack-style chat without the system internals"
          >
            User view
          </a>
          <ModeBadge />
        </div>
      </header>

      <div ref={scroller} className="scroll-thin min-h-0 flex-1 overflow-y-auto py-2" data-testid="chat-messages">
        {st.seqs.length === 0 ? (
          <div className="flex h-full flex-col items-center justify-center gap-2 px-10 text-center" data-testid="chat-empty">
            <div className="flex -space-x-1.5">
              {['Alice', 'Bob', 'Carol', 'Dave'].map((p) => (
                <span key={p} className="h-6 w-6 rounded-full ring-2 ring-white" style={{ background: personaColour(p), opacity: 0.55 }} />
              ))}
            </div>
            <p className="text-[0.93rem] text-ink-500">
              {replay ? 'Nothing has been said yet. Press play or scrub forward.' : 'Pick a scenario and press Run, or type a message'}
            </p>
          </div>
        ) : (
          threads.main.map((seq) => {
            const replies = threads.replies[seq];
            if (!replies) return row(seq, null);
            const open = threadOpen(threadsOpen, seq);
            return (
              <div key={seq} data-testid="thread-host" data-seq={seq}>
                {row(
                  seq,
                  null,
                  <ThreadToggle
                    count={replies.length}
                    who={participants(replies)}
                    lastT={st.messages[replies[replies.length - 1]].t}
                    t0={st.t0}
                    open={open}
                    onToggle={() => toggleThread(seq)}
                  />,
                )}
                {open && (
                  <div data-testid="thread" data-host={seq} className="mb-1.5 ml-[1.65rem] mr-4 border-l-2 border-ink-200 pl-[0.95rem]">
                    {replies.map((r) => row(r, seq))}
                  </div>
                )}
              </div>
            );
          })
        )}
      </div>

      {replay ? (
        <div className="flex h-[3.25rem] shrink-0 items-center border-t border-ink-200 bg-ink-50 px-4 text-[0.87rem] text-ink-500">
          Replay is read-only. Switch to Live to send messages.
        </div>
      ) : (
        <Composer />
      )}
    </section>
  );
}
