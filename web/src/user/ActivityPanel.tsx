// The Activity panel: a quiet, live view of what Chorus is doing, one box per
// thread agent. Everything here is derived from the events the user view already folds.
import { useEffect, useMemo, useState } from 'react';
import { MentionText } from '../components/Mentions';
import { chatThreads } from '../state/reducer';
import { Avatar } from './bits';
import { AGENT_STATE_LABEL, agentCards, agentSummary, fmtDuration, toolRows, type ActivityRow, type AgentCard, type AgentState, type ToolRow } from './logic';
import { useUser } from './store';
// lanes: remove this import, the lines marked `// lanes` below, and web/src/user/lanes/ to drop the feature
import { LANES_ENABLED, lanesPanelWidth, LanesTabs, LanesView, useLanesTab } from './lanes';

/** Re-render on a timer while something is in flight, so elapsed times move. */
function useClock(running: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!running) return;
    setNow(Date.now());
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [running]);
  return now;
}

const AGENT_PILL: Record<AgentState, string> = {
  working: 'bg-accent-50 text-accent-700',
  starting: 'bg-accent-50 text-accent-700',
  idle: 'bg-emerald-50 text-emerald-700',
  retired: 'bg-ink-100 text-ink-500',
};
const AGENT_TIP: Record<AgentState, string> = {
  working: 'Answering a request in this thread right now',
  starting: 'A request is waiting for this thread\u2019s agent to pick it up',
  idle: 'Nothing to do. Still holds this thread\u2019s context, so a follow-up is picked up straight away',
  retired: 'Shut down after the thread went quiet. A new message here starts a fresh agent, briefed from the board',
};
const fieldName = 'w-[58px] shrink-0 pt-px text-[11px] font-semibold uppercase tracking-wide text-ink-400';

function RequestLine({ row, onOpen }: { row: ActivityRow; onOpen: () => void }) {
  return (
    <button type="button" data-testid="activity-row" data-request={row.label} onClick={onOpen} title="Open thread" className="flex w-full min-w-0 items-center gap-1.5 text-left hover:underline">
      <span className="shrink-0 rounded-[4px] bg-ink-100 px-1 font-mono text-[11px] font-semibold leading-[18px] text-ink-600">{row.label}</span>
      <span className="min-w-0 flex-1 truncate text-[13px] leading-5 text-ink-700" data-testid="activity-title">
        <MentionText text={row.title} />
      </span>
    </button>
  );
}

function AgentBox({ card, now, active, onOpen }: { card: AgentCard; now: number; active: boolean; onOpen: (rid: string) => void }) {
  const cur = card.current;
  const done = [card.answered > 0 ? `${card.answered} answered` : '', card.closed > 0 ? `${card.closed} closed` : ''].filter(Boolean).join(' · ');
  const tools = [...card.wrote.map((n) => `wrote ${n}`), ...card.reused.map((n) => `reused ${n}`)];
  return (
    <li data-testid="agent-card" data-agent={card.agent ?? ''} data-state={card.state} data-active={active || undefined} className={`rounded-lg border px-3 py-2.5 ${active ? 'border-accent-200 bg-accent-50/40' : 'border-ink-200 bg-white'}`}>
      <button type="button" data-testid="agent-open" onClick={() => onOpen(card.rootId)} title="Open thread" className="block w-full text-left">
        <span className="flex h-5 items-center gap-1.5">
          <span className="rounded-[4px] bg-ink-800 px-1.5 font-mono text-[11px] font-semibold leading-[18px] text-white" data-testid="agent-id">
            {card.agent ? `Agent ${card.agent}` : 'Agent'}
          </span>
          <Avatar name={card.owner} isAgent={false} size={16} />
          <span className="min-w-0 flex-1 truncate text-[13px] font-semibold text-ink-800">{card.owner}&rsquo;s thread</span>
          <span data-testid="agent-state" title={AGENT_TIP[card.state]} className={`inline-flex h-5 shrink-0 cursor-help items-center gap-1 rounded-full px-2 text-[11.5px] font-semibold leading-none ${AGENT_PILL[card.state]}`}>
            {card.state === 'working' && <span className="u-pulse h-1.5 w-1.5 rounded-full bg-accent-500" aria-hidden />}
            {AGENT_STATE_LABEL[card.state]}
          </span>
        </span>
        <span className="mt-1 block truncate text-[13px] leading-5 text-ink-500" data-testid="agent-topic">
          <MentionText text={card.topic} />
        </span>
      </button>
      <dl className="mt-2 space-y-1.5 border-t border-ink-100 pt-2">
        <div className="flex gap-2" data-testid="agent-current">
          <dt className={fieldName}>Current</dt>
          <dd className="min-w-0 flex-1">
            {cur ? (
              <>
                <RequestLine row={cur} onOpen={() => onOpen(cur.id)} />
                {cur.now && (
                  <span className="mt-0.5 block" data-testid="activity-now">
                    <span className="flex items-center gap-1.5 text-[12.5px] font-medium leading-5 text-accent-700">
                      <span className="u-spinner shrink-0" aria-hidden />
                      <span className="min-w-0 flex-1 truncate">{cur.now.text}</span>
                      {cur.since !== null && <span className="shrink-0 font-normal tabular-nums text-ink-400">{fmtDuration(now - cur.since)}</span>}
                    </span>
                    {cur.now.subs.length > 0 && (
                      <span className="ml-[5px] mt-0.5 block border-l border-accent-200 pl-3">
                        {cur.now.subs.map((s) => (
                          <span key={s.key} data-testid="activity-sub" className="block truncate text-[12px] leading-[18px] text-ink-500">
                            {s.text}
                          </span>
                        ))}
                      </span>
                    )}
                  </span>
                )}
                {cur.badges.length > 0 && (
                  <span className="mt-1 flex flex-wrap gap-1 text-[11.5px] leading-4 text-ink-500">
                    {cur.badges.map((b) => (
                      <span key={b.key} data-testid="activity-badge" data-badge={b.key} title={b.tip} className={`rounded-[4px] border border-ink-200 px-1 ${b.tip ? 'cursor-help' : ''}`}>
                        {b.text}
                      </span>
                    ))}
                  </span>
                )}
              </>
            ) : (
              <span className="text-[13px] leading-5 text-ink-400">Nothing right now</span>
            )}
          </dd>
        </div>
        <div className="flex gap-2" data-testid="agent-queue">
          <dt className={fieldName}>In queue</dt>
          <dd className="min-w-0 flex-1 space-y-0.5">
            {card.queue.length === 0 ? <span className="text-[13px] leading-5 text-ink-400">Empty</span> : card.queue.map((r) => <RequestLine key={r.id} row={r} onOpen={() => onOpen(r.id)} />)}
          </dd>
        </div>
        <div className="flex gap-2" data-testid="agent-done">
          <dt className={fieldName}>Done</dt>
          <dd className="min-w-0 flex-1 text-[13px] leading-5 tabular-nums text-ink-600">{done || <span className="text-ink-400">None yet</span>}</dd>
        </div>
        {tools.length > 0 && (
          <div className="flex gap-2" data-testid="agent-tools">
            <dt className={fieldName}>Tools</dt>
            <dd className="flex min-w-0 flex-1 flex-wrap gap-1 pt-0.5 text-[11.5px] leading-4 text-ink-500">
              {tools.map((t) => (
                <span key={t} data-testid="agent-tool" className="rounded-[4px] border border-ink-200 px-1 font-mono">
                  {t}
                </span>
              ))}
            </dd>
          </div>
        )}
      </dl>
    </li>
  );
}

/** A tool created or used this recently is briefly highlighted. */
const TOOL_FLASH_MS = 2500;

function ToolItem({ tool, open, onToggle }: { tool: ToolRow; open: boolean; onToggle: () => void }) {
  const fresh = Date.now() - tool.touchedAt < TOOL_FLASH_MS;
  return (
    // The list keys this by the touch, so the highlight replays each time the tool is written or used.
    <li data-testid="toolbox-tool" data-tool={tool.name} className={`rounded-lg ${fresh ? 'u-flash' : ''}`}>
      <button
        type="button"
        data-testid="toolbox-row"
        aria-expanded={open}
        onClick={onToggle}
        className={`block w-full rounded-lg px-3 py-2 text-left transition-colors duration-150 ${open ? '' : 'hover:bg-ink-50'}`}
      >
        <span className="flex h-5 items-center gap-1.5">
          <svg width="9" height="9" viewBox="0 0 10 10" aria-hidden className={`shrink-0 text-ink-400 transition-transform duration-150 ${open ? 'rotate-90' : ''}`}>
            <path d="M3 1.5 L7 5 L3 8.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span className="min-w-0 flex-1 truncate font-mono text-[12.5px] font-semibold text-ink-800">{tool.name}</span>
          <span className="shrink-0 text-[11.5px] tabular-nums text-ink-400" data-testid="toolbox-meta">
            by {tool.byLabel}
            {tool.version > 1 && ` · v${tool.version}`} · {tool.uses > 0 ? `used ${tool.uses}×` : 'unused'}
          </span>
        </span>
        {tool.description && <span className={`mt-0.5 block pl-[15px] text-[12.5px] leading-[18px] text-ink-500 ${open ? '' : 'truncate'}`}>{tool.description}</span>}
      </button>
      {open && (
        <div className="px-3 pb-2.5 pl-[27px]" data-testid="toolbox-detail">
          {tool.params && (
            <div className="mb-1.5 break-words font-mono text-[11.5px] leading-[17px] text-ink-600" data-testid="toolbox-params">
              <span className="font-sans text-ink-400">Parameters </span>
              {tool.params}
            </div>
          )}
          <pre className="scroll-thin max-h-[220px] overflow-auto rounded-md border border-ink-200 bg-ink-50 p-2 font-mono text-[11px] leading-[16px] text-ink-700" data-testid="toolbox-code">
            {tool.code}
          </pre>
        </div>
      )}
    </li>
  );
}

const sectionTitle = 'px-3 pb-1 text-[12px] font-semibold uppercase tracking-wider text-ink-400';

export default function ActivityPanel() {
  const open = useUser((s) => s.activityOpen);
  const st = useUser((s) => s.state);
  const work = useUser((s) => s.work);
  const thread = useUser((s) => s.thread);
  const toggle = useUser((s) => s.toggleActivity);
  const openRequest = useUser((s) => s.openRequest);
  const toolbox = useUser((s) => s.toolbox);
  const chatId = useUser((s) => s.chatId);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [tab, setTab] = useLanesTab(useUser((s) => s.trace)); // lanes: a trace opens on the Lanes tab
  const lanes = LANES_ENABLED && tab === 'lanes'; // lanes
  useEffect(() => setExpanded({}), [chatId]);
  const cards = useMemo(() => (open ? agentCards(st, work, toolbox) : []), [open, st, work, toolbox]);
  const rootOf = useMemo(() => chatThreads(st).rootOf, [st]);
  const tools = useMemo(() => (open ? toolRows(st, toolbox) : []), [open, st.requests, toolbox]); // eslint-disable-line react-hooks/exhaustive-deps
  const now = useClock(open && cards.some((c) => c.current !== null));
  if (!open) return null;

  return (
    <aside className={`u-panel flex ${lanes ? lanesPanelWidth(thread !== null) /* lanes */ : 'w-[320px]'} shrink-0 flex-col border-l border-ink-200 bg-white`} data-testid="activity-panel" aria-label="Activity">
      <header className="flex h-[52px] shrink-0 items-center gap-2 border-b border-ink-200 pl-4 pr-2.5">
        <div className="min-w-0 leading-tight">
          <h2 className="text-[15px] font-bold tracking-tight text-ink-900">Activity</h2>
          <div className="truncate text-[12px] tabular-nums text-ink-500" data-testid="activity-summary" aria-live="polite">
            {agentSummary(cards, toolbox)}
          </div>
        </div>
        <button
          type="button"
          data-testid="activity-close"
          aria-label="Close activity"
          title="Close"
          onClick={() => toggle(false)}
          className="ml-auto flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-ink-500 hover:bg-ink-100 hover:text-ink-900"
        >
          <svg width="14" height="14" viewBox="0 0 14 14" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden>
            <path d="M2.5 2.5l9 9M11.5 2.5l-9 9" />
          </svg>
        </button>
      </header>
      {LANES_ENABLED && <LanesTabs tab={tab} onChange={setTab} /> /* lanes */}
      {lanes && <LanesView onOpen={openRequest} /> /* lanes */}
      <div className={`scroll-thin min-h-0 flex-1 overflow-y-auto px-2 pb-3 ${lanes ? 'hidden' /* lanes */ : ''}`}>
        <h3 className={`${sectionTitle} pt-3.5`}>Agents{cards.length > 0 && <span className="font-medium tabular-nums"> · {cards.length}</span>}</h3>
        <p className="px-3 pb-2 text-[12px] leading-[17px] text-ink-400">One agent per thread. Threads run in parallel; requests inside a thread are answered one at a time.</p>
        {cards.length === 0 ? (
          <div className="px-3 pb-2 pt-1" data-testid="activity-empty">
            <p className="text-[13.5px] font-semibold leading-5 text-ink-700">No agents yet.</p>
            <p className="text-[13px] leading-5 text-ink-500">Ask Chorus something.</p>
          </div>
        ) : (
          <ul className="space-y-2 px-1" data-testid="activity-agents">
            {cards.map((c) => {
              const origin = st.requests[c.rootId]?.origin_seq;
              return <AgentBox key={c.threadId} card={c} now={now} active={thread !== null && origin !== undefined && thread === (rootOf[origin] ?? origin)} onOpen={openRequest} />;
            })}
          </ul>
        )}
        <h3 className={`${sectionTitle} mt-3 border-t border-ink-100 pt-4`} data-testid="toolbox-title">
          Toolbox{tools.length > 0 && <span className="font-medium tabular-nums"> · {tools.length}</span>}
        </h3>
        {tools.length === 0 ? (
          <p className="px-3 pt-1 text-[13px] leading-5 text-ink-500" data-testid="toolbox-empty">
            Empty. Chorus writes its own tools as it needs them, and every worker can reuse them.
          </p>
        ) : (
          <ul className="space-y-px" data-testid="toolbox">
            {tools.map((t) => (
              <ToolItem key={`${t.name}:${t.touchedAt}`} tool={t} open={!!expanded[t.name]} onToggle={() => setExpanded((e) => ({ ...e, [t.name]: !e[t.name] }))} />
            ))}
          </ul>
        )}
      </div>
    </aside>
  );
}

export function ActivityIcon({ size = 15 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.500" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d="M1.500 8.500h2.700l1.900-5 3.200 9 1.900-4h3.300" />
    </svg>
  );
}
