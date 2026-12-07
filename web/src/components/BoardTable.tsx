import { MentionText } from './Mentions';
import { Fragment, useState } from 'react';
import type { BoardCell, UIState } from '../state/reducer';
import { useNow, useStore, viewState } from '../state/store';
import type { Request } from '../state/types.gen';
import { clip, PanelHeader, personaColour, PhasePill } from './ui';

const FLASH_S = 1.2; // a cell that changed within this many seconds is highlighted

function agentOf(st: UIState, r: Request): { id: string; live: boolean } | null {
  const live = st.agentIds.find((id) => st.agents[id].live && st.agents[id].thread_id === r.thread_id);
  if (live) return { id: live, live: true };
  const last = st.requestAgent[r.id];
  return last ? { id: last, live: false } : null;
}

function Detail({ st, r }: { st: UIState; r: Request }) {
  const replies = st.seqs.map((s) => st.messages[s]).filter((m) => m.request_id === r.id);
  return (
    <div className="grid grid-cols-2 gap-6 border-l-[3px] border-accent-500 bg-ink-50 px-4 py-2.5 text-[0.85rem]" data-testid={`board-detail-${r.label}`}>
      <div className="min-w-0">
        <div className="panel-title mb-1">Turns</div>
        {r.turns.map((t) => (
          <div key={`${t.seq}-${t.kind}`} className="flex gap-2 py-0.5 leading-snug">
            <span className="w-8 shrink-0 font-mono text-[0.76rem] text-ink-400">#{t.seq}</span>
            <span className="w-11 shrink-0 font-medium" style={{ color: personaColour(t.sender) }}>
              {t.sender}
            </span>
            <span className="min-w-0 flex-1 text-ink-700">
              <MentionText text={t.text} />
              {t.kind !== 'create' && <span className="ml-1.5 text-[0.76rem] text-ink-400">{t.kind === 'amend' ? 'amend' : 'dependency changed'}</span>}
            </span>
          </div>
        ))}
        {r.low_confidence && <div className="mt-1 text-[0.8rem] text-ink-500">Router was unsure: {r.default_reading ?? 'took the default reading'}.</div>}
      </div>
      <div className="min-w-0">
        <div className="panel-title mb-1">Replies</div>
        {replies.length === 0 && <div className="text-ink-400">None yet</div>}
        {replies.map((m) => (
          <div key={m.seq} className="flex gap-2 py-0.5 leading-snug">
            <span className="w-8 shrink-0 font-mono text-[0.76rem] text-ink-400">#{m.seq}</span>
            <span className="w-[6.6rem] shrink-0 whitespace-nowrap text-ink-500">
              {m.reply_kind}
              {m.version !== null && <span className="ml-1 font-mono text-[0.76rem]">v{m.version}</span>}
            </span>
            <span className={`min-w-0 flex-1 ${m.reply_kind === 'failure' ? 'text-red-700' : 'text-ink-700'}`}>
              <MentionText text={m.text} />
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

export default function BoardTable() {
  const st = useStore(viewState);
  const selected = useStore((s) => s.selected);
  const select = useStore((s) => s.select);
  const now = useNow();
  const [open, setOpen] = useState<Record<string, boolean>>({});

  const flash = (rid: string, cell: BoardCell) => {
    const t = st.cellT[rid]?.[cell];
    return t !== undefined && now - t >= 0 && now - t < FLASH_S ? 'bg-accent-100' : '';
  };
  const td = 'h-9 px-2 align-middle transition-colors duration-500';
  const owing = st.requestIds.filter((id) => st.requests[id].status === 'active' && !st.requests[id].settled).length;

  return (
    <section className="flex min-h-0 flex-[1_1_0] flex-col border-b border-ink-200 bg-white" data-testid="board">
      <PanelHeader title="Board">
        <span className="text-[0.76rem] text-ink-500">
          {st.requestIds.length === 0 ? 'one row per request' : `${st.requestIds.length} request${st.requestIds.length === 1 ? '' : 's'}, ${owing} owing a reply`}
        </span>
      </PanelHeader>
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto">
        <table className="w-full table-fixed border-collapse text-[0.87rem]">
          <colgroup>
            <col className="w-[4.2rem]" />
            <col />
            <col className="w-[5.2rem]" />
            <col className="w-[5rem]" />
            <col className="w-[10.5rem]" />
            <col className="w-[4.2rem]" />
            <col className="w-[7.2rem]" />
          </colgroup>
          <thead className="sticky top-0 z-10 bg-white">
            <tr className="text-left text-[0.72rem] font-medium uppercase tracking-wider text-ink-400 shadow-[inset_0_-1px_0_#eeeef0]">
              <th className="h-7 pl-4 pr-2 font-medium">Req</th>
              <th className="px-2 font-medium">Title</th>
              <th className="px-2 font-medium">From</th>
              <th className="px-2 font-medium">Version</th>
              <th className="px-2 font-medium">Posted</th>
              <th className="px-2 font-medium">Agent</th>
              <th className="px-2 pr-4 font-medium">Phase</th>
            </tr>
          </thead>
          <tbody>
            {st.requestIds.length === 0 &&
              [0, 1, 2].map((i) => (
                <tr key={i} className="border-b border-ink-100" data-testid="board-placeholder">
                  {[28, [220, 160, 190][i], 40, 24, 24, 22, 60].map((w, k) => (
                    <td key={k} className={`h-9 ${k === 0 ? 'pl-4 pr-2' : 'px-2'}`}>
                      <div className="h-2.5 rounded bg-ink-100" style={{ width: w }} />
                    </td>
                  ))}
                </tr>
              ))}
            {st.requestIds.map((id) => {
              const r = st.requests[id];
              const isSel = id === selected;
              const isOpen = !!open[id];
              const owes = r.status === 'active' && r.emitted !== r.version;
              const agent = agentOf(st, r);
              const title = r.turns.find((t) => t.kind === 'create')?.text ?? r.turns[0]?.text ?? '';
              return (
                <Fragment key={id}>
                  <tr
                    data-testid={`board-row-${r.label}`}
                    data-selected={isSel || undefined}
                    data-owes={owes || undefined}
                    aria-expanded={isOpen}
                    onClick={() => {
                      select(id);
                      setOpen((o) => ({ ...o, [id]: !o[id] }));
                    }}
                    className={`cursor-pointer border-b border-ink-100 ${isSel ? 'bg-accent-50' : 'hover:bg-ink-50'}`}
                  >
                    <td className={`h-9 pl-0 pr-2 align-middle ${isSel ? 'shadow-[inset_3px_0_0_#4c5bdc]' : ''}`}>
                      <span className="flex items-center gap-1 pl-1.5">
                        <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden className={`shrink-0 text-ink-400 transition-transform ${isOpen ? 'rotate-90' : ''}`}>
                          <path d="M3 1.5 L7 5 L3 8.5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
                        </svg>
                        <span className="font-mono text-[0.87rem] font-semibold text-ink-900">{r.label}</span>
                      </span>
                    </td>
                    <td className={`${td} truncate text-ink-700`} title={title}>
                      {r.depends_on && <span className="mr-1.5 text-ink-400">↳ {st.requests[r.depends_on]?.label}</span>}
                      {clip(title, 60)}
                      {r.low_confidence && (
                        <span className="tag ml-2 bg-ink-100 font-sans text-ink-600" title={r.default_reading ?? undefined}>
                          default reading
                        </span>
                      )}
                    </td>
                    <td className={`${td} truncate text-ink-600`}>{r.requester}</td>
                    <td className={`${td} font-mono ${flash(id, 'version')}`} data-testid="board-version" data-value={r.version}>
                      v{r.version}
                    </td>
                    <td className={`${td} whitespace-nowrap font-mono ${flash(id, 'posted')}`} data-testid="board-posted" data-value={r.emitted ?? ''}>
                      <span className={r.emitted === null ? 'text-ink-300' : owes ? 'text-ink-500' : ''}>{r.emitted === null ? '—' : `v${r.emitted}`}</span>
                      {owes && (
                        <span data-testid="owes-reply" className="tag ml-2 bg-accent-600 font-sans text-[0.7rem] text-white">
                          owes a reply
                        </span>
                      )}
                    </td>
                    <td className={`${td} font-mono ${agent && !agent.live ? 'text-ink-400' : ''} ${flash(id, 'agent')}`} data-testid="board-agent">
                      {agent?.id ?? <span className="text-ink-300">—</span>}
                    </td>
                    <td className={`${td} pr-4 ${flash(id, 'phase')}`} data-testid="board-phase">
                      <PhasePill phase={r.phase} />
                    </td>
                  </tr>
                  {isOpen && (
                    <tr className="border-b border-ink-100">
                      <td colSpan={7} className="p-0">
                        <Detail st={st} r={r} />
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
