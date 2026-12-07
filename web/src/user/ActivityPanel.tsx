// The Activity panel: a quiet, live view of what Chorus is doing, one row per
// request. Everything here is derived from the events the user view already folds.
import { useEffect, useMemo, useState } from 'react';
import { MentionText } from '../components/Mentions';
import { Avatar } from './bits';
import { activityRows, activitySummary, fmtDuration, STATUS_LABEL, toolRows, type ActivityRow, type RequestStatus, type ToolRow } from './logic';
import { useUser } from './store';

const PILL: Record<RequestStatus, string> = {
  queued: 'bg-ink-100 text-ink-600',
  working: 'bg-accent-50 text-accent-700',
  updating: 'bg-accent-50 text-accent-700',
  answered: 'bg-emerald-50 text-emerald-700',
  cancelled: 'bg-ink-100 text-ink-400',
  failed: 'bg-red-50 text-red-700',
};

function StatusPill({ status }: { status: RequestStatus }) {
  return (
    <span
      data-testid="activity-status"
      data-status={status}
      className={`inline-flex h-5 shrink-0 items-center gap-1 rounded-full px-2 text-[11.5px] font-semibold leading-none ${PILL[status]}`}
    >
      {status === 'working' && <span className="u-pulse h-1.5 w-1.5 rounded-full bg-accent-500" aria-hidden />}
      {status === 'updating' && (
        <svg width="10" height="10" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden className="u-pulse">
          <path d="M10 6a4 4 0 1 1-1.2-2.850M10 1.800v2.400H7.600" />
        </svg>
      )}
      {status === 'answered' && (
        <svg width="10" height="10" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.800" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
          <path d="M2.500 6.300l2.300 2.300 4.700-5" />
        </svg>
      )}
      {STATUS_LABEL[status]}
    </span>
  );
}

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

function RequestRow({ row, now, active, onOpen }: { row: ActivityRow; now: number; active: boolean; onOpen: () => void }) {
  const live = row.since !== null;
  const done = row.status === 'cancelled' || row.status === 'failed';
  const time = live ? `${row.status === 'queued' ? 'waiting ' : ''}${fmtDuration(now - (row.since ?? now))}` : row.answeredMs !== null ? `answered in ${fmtDuration(row.answeredMs, true)}` : null;
  const meta = [row.agent, time].filter(Boolean);
  return (
    <li>
      <button
        type="button"
        data-testid="activity-row"
        data-request={row.label}
        data-active={active || undefined}
        onClick={onOpen}
        title="Open thread"
        className={`block w-full rounded-lg px-3 py-2.5 text-left transition-colors duration-150 ${active ? 'bg-accent-50/70' : 'hover:bg-ink-50'}`}
      >
        <span className="flex h-5 items-center gap-1.5">
          <span className="rounded-[4px] bg-ink-100 px-1 font-mono text-[11px] font-semibold leading-[18px] text-ink-600">{row.label}</span>
          <Avatar name={row.requester} isAgent={false} size={16} />
          <span className="min-w-0 flex-1 truncate text-[13px] font-semibold text-ink-800">{row.requester}</span>
          <StatusPill status={row.status} />
        </span>
        <span className={`mt-1 block truncate text-[13.5px] leading-5 ${done ? 'text-ink-400' : 'text-ink-700'}`} data-testid="activity-title">
          <MentionText text={row.title} />
        </span>
        {row.now && (
          <span className="mt-1 block" data-testid="activity-now">
            <span className="flex items-center gap-1.5 text-[12.5px] font-medium leading-5 text-accent-700">
              <span className="u-spinner shrink-0" aria-hidden />
              <span className="min-w-0 truncate">{row.now.text}</span>
            </span>
            {row.now.subs.length > 0 && (
              <span className="ml-[5px] mt-0.5 block border-l border-accent-200 pl-3">
                {row.now.subs.map((s) => (
                  <span key={s.key} data-testid="activity-sub" className="block truncate text-[12px] leading-[18px] text-ink-500">
                    {s.text}
                  </span>
                ))}
              </span>
            )}
          </span>
        )}
        {(meta.length > 0 || row.badges.length > 0) && (
          <span className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[11.5px] leading-[18px] text-ink-400" data-testid="activity-meta">
            {meta.length > 0 && <span className="tabular-nums">{meta.join(' · ')}</span>}
            {row.badges.map((b) => (
              <span
                key={b.key}
                data-testid="activity-badge"
                data-badge={b.key}
                title={b.tip}
                className={`rounded-[4px] border border-ink-200 px-1 leading-4 text-ink-500 ${b.tip ? 'cursor-help' : ''}`}
              >
                {b.text}
              </span>
            ))}
          </span>
        )}
      </button>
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
  useEffect(() => setExpanded({}), [chatId]);
  const rows = useMemo(() => (open ? activityRows(st, work, toolbox) : []), [open, st, work, toolbox]);
  const tools = useMemo(() => (open ? toolRows(st, toolbox) : []), [open, st.requests, toolbox]); // eslint-disable-line react-hooks/exhaustive-deps
  const now = useClock(open && rows.some((r) => r.since !== null));
  if (!open) return null;

  return (
    <aside className="u-panel flex w-[320px] shrink-0 flex-col border-l border-ink-200 bg-white" data-testid="activity-panel" aria-label="Activity">
      <header className="flex h-[52px] shrink-0 items-center gap-2 border-b border-ink-200 pl-4 pr-2.5">
        <div className="min-w-0 leading-tight">
          <h2 className="text-[15px] font-bold tracking-tight text-ink-900">Activity</h2>
          <div className="truncate text-[12px] tabular-nums text-ink-500" data-testid="activity-summary" aria-live="polite">
            {activitySummary(st, toolbox)}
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
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto px-2 pb-3">
        <h3 className={`${sectionTitle} pt-3.5`}>Requests</h3>
        {rows.length === 0 ? (
          <div className="px-3 pb-2 pt-1" data-testid="activity-empty">
            <p className="text-[13.5px] font-semibold leading-5 text-ink-700">No requests yet.</p>
            <p className="text-[13px] leading-5 text-ink-500">Ask Chorus something.</p>
          </div>
        ) : (
          <ul className="space-y-px" data-testid="activity-requests">
            {rows.map((row) => (
              <RequestRow key={row.id} row={row} now={now} active={thread !== null && thread === row.origin} onOpen={() => openRequest(row.id)} />
            ))}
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
      <footer className="flex h-9 shrink-0 items-center border-t border-ink-100 px-4">
        <a href="/" target="_blank" rel="noreferrer" data-testid="system-view-link" className="text-[12px] text-ink-400 hover:text-ink-700 hover:underline">
          Full system view ↗
        </a>
      </footer>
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
