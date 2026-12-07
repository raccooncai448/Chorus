import { useEffect, useMemo, useRef } from 'react';
import { messageRequests } from '../state/reducer';
import { badgeOf, isReplay, useStore, viewState } from '../state/store';
import type { Message } from '../state/types.gen';
import Composer from './Composer';
import { personaColour, rel } from './ui';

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

function Avatar({ m }: { m: Message }) {
  if (m.is_agent) {
    return (
      <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-accent-600 text-[0.72rem] font-semibold text-white">
        Ag
      </div>
    );
  }
  return (
    <div
      className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-[0.78rem] font-semibold text-white"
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
        {parent.is_agent ? 'Agent' : parent.sender}
      </span>
      <span className="truncate">{parent.text}</span>
    </div>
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
  onSelect,
  onReply,
}: {
  m: Message;
  parent: Message | undefined;
  t0: number | null;
  label: string | null;
  selected: boolean;
  selectable: boolean;
  replay: boolean;
  onSelect: () => void;
  onReply: () => void;
}) {
  const correction = m.reply_kind === 'correction';
  const muted = m.reply_kind === 'cancel_ack' || m.reply_kind === 'failure';
  return (
    <div
      data-testid={m.is_agent ? 'msg-agent' : 'msg-human'}
      data-seq={m.seq}
      data-kind={m.reply_kind ?? undefined}
      data-selected={selected || undefined}
      onClick={selectable ? onSelect : undefined}
      className={`group relative flex gap-2.5 border-l-[3px] py-1.5 pr-4 ${correction ? 'pl-[2.85rem]' : 'pl-[0.8rem]'} ${
        selected ? 'border-accent-500 bg-accent-50' : 'border-transparent hover:bg-ink-50'
      } ${selectable ? 'cursor-pointer' : ''} ${muted ? 'opacity-60' : ''}`}
    >
      {correction && <span aria-hidden className="absolute left-[1.55rem] top-0 h-[1.35rem] w-3 rounded-bl-md border-b-2 border-l-2 border-ink-200" />}
      <Avatar m={m} />
      <div className="min-w-0 flex-1">
        <div className="flex h-5 items-center gap-2">
          <span
            className={`text-[0.87rem] font-semibold ${m.is_agent ? 'text-accent-700' : ''}`}
            style={m.is_agent ? undefined : { color: personaColour(m.sender) }}
          >
            {m.is_agent ? 'Agent' : m.sender}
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
        {m.reply_to !== null && <Quote parent={parent} />}
        <div className={`whitespace-pre-wrap break-words text-[0.93rem] leading-[1.4] ${muted ? 'italic text-ink-500' : 'text-ink-800'}`}>{m.text}</div>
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
  const scenario = useStore((s) => (s.tab === 'replay' ? s.replay.trace?.scenario : s.live.scenario) ?? null);
  const byMsg = useMemo(() => messageRequests(st), [st.requests, st.messages]); // eslint-disable-line react-hooks/exhaustive-deps
  const scroller = useRef<HTMLDivElement>(null);

  const last = st.seqs.length ? st.seqs[st.seqs.length - 1] : 0;
  useEffect(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [last]);

  return (
    <section className="flex min-h-0 min-w-0 flex-col border-r border-ink-200 bg-white" data-testid="chat-panel">
      <header className="flex h-[3.25rem] shrink-0 items-center gap-3 border-b border-ink-200 px-4">
        <h1 className="text-[1.07rem] font-semibold tracking-tight text-ink-900">Chorus</h1>
        <span className="truncate text-[0.87rem] text-ink-500">{scenario ? scenario : 'group chat'}</span>
        <div className="ml-auto flex items-center gap-2">
          <ConnPill />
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
          st.seqs.map((seq) => {
            const m = st.messages[seq];
            const rid = byMsg[seq] ?? null;
            return (
              <Row
                key={seq}
                m={m}
                parent={m.reply_to !== null ? st.messages[m.reply_to] : undefined}
                t0={st.t0}
                label={rid ? (st.requests[rid]?.label ?? null) : null}
                selected={rid !== null && rid === selected}
                selectable={rid !== null}
                replay={replay}
                onSelect={() => select(rid === selected ? null : rid)}
                onReply={() => setReplyTo(seq)}
              />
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
