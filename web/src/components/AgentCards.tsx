import { isReplay, useNow, useStore, viewState } from '../state/store';
import { PhasePill } from './ui';

const GONE_S = 5; // retired and crashed agents stay, greyed, for this long

function Stat({ k, children }: { k: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-2 leading-[1.5rem]">
      <span className="text-[0.76rem] text-ink-400">{k}</span>
      <span className="truncate font-mono text-[0.82rem] text-ink-700">{children}</span>
    </div>
  );
}

export default function AgentCards() {
  const st = useStore(viewState);
  const replay = useStore(isReplay);
  const kill = useStore((s) => s.killAgent);
  const keepAlive = useStore((s) => {
    const fromRun = viewState(s).run?.config?.KEEP_ALIVE_S;
    const fromDefaults = s.config?.defaults?.KEEP_ALIVE_S;
    return typeof fromRun === 'number' ? fromRun : typeof fromDefaults === 'number' ? fromDefaults : 120;
  });
  const now = useNow();
  const label = (rid: string | null) => (rid ? (st.requests[rid]?.label ?? rid) : null);

  const shown = st.agentIds
    .map((id) => st.agents[id])
    .filter((a) => a.live || (st.agentGone[a.id] !== undefined && now - st.agentGone[a.id] < GONE_S));

  if (!shown.length) {
    return (
      <div className="flex h-full items-center justify-center text-[0.87rem] text-ink-400" data-testid="agents-empty">
        {st.agentIds.length ? 'No live agents. Every thread has gone quiet.' : 'No agents yet. One is spawned per thread.'}
      </div>
    );
  }

  return (
    <div className="scroll-thin grid h-full auto-rows-min grid-cols-4 gap-2.5 overflow-y-auto p-3" data-testid="agent-cards">
      {shown.map((a) => {
        const gone = !a.live;
        const idleLeft = a.phase === 'idle' && a.idle_since_t !== null ? Math.max(0, a.idle_since_t + keepAlive - now) : null;
        return (
          <div
            key={a.id}
            data-testid={`agent-card-${a.id}`}
            data-gone={gone || undefined}
            className={`rounded-lg border px-3 pb-2 pt-2 transition-opacity ${gone ? 'border-ink-200 bg-ink-50 opacity-45' : 'border-ink-200 bg-white'}`}
          >
            <div className="mb-1 flex items-center gap-2">
              <span className="font-mono text-[1rem] font-semibold text-ink-900">{a.id}</span>
              <PhasePill phase={a.phase} />
              {!replay && !gone && (
                <button
                  type="button"
                  data-testid={`kill-${a.id}`}
                  onClick={() => void kill(a.id)}
                  className="ml-auto h-6 rounded border border-ink-200 px-2 text-[0.76rem] font-medium text-ink-600 hover:border-red-300 hover:bg-red-50 hover:text-red-700"
                  title="Cancel this agent's task; the supervisor restarts its work"
                >
                  kill
                </button>
              )}
            </div>
            <Stat k="thread">{label(a.thread_id)}</Stat>
            <Stat k="request">{label(a.current_request) ?? '—'}</Stat>
            <Stat k="tool">{a.current_tool ?? '—'}</Stat>
            <Stat k="steps · context">
              {a.steps} · {a.input_tokens.toLocaleString()} tok
            </Stat>
            <div className="mt-1 h-[1.1rem]">
              {idleLeft !== null && (
                <div className="flex items-center gap-2" title="Idle time left before this agent retires">
                  <div className="h-1 flex-1 overflow-hidden rounded-full bg-ink-100">
                    <div className="h-full rounded-full bg-ink-400" style={{ width: `${Math.min(100, (idleLeft / keepAlive) * 100)}%` }} />
                  </div>
                  <span className="font-mono text-[0.72rem] text-ink-500" data-testid="idle-countdown">
                    retires in {Math.ceil(idleLeft)} s
                  </span>
                </div>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}
