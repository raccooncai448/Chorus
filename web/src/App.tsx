import { useEffect, useState } from 'react';
import AgentCards from './components/AgentCards';
import BoardTable from './components/BoardTable';
import ChatPanel from './components/ChatPanel';
import EventFeed from './components/EventFeed';
import MetricsBar from './components/MetricsBar';
import StageStrip from './components/StageStrip';
import Timeline from './components/Timeline';
import Transport from './components/Transport';
import type { TraceFile } from './api';
import { useStore, viewState } from './state/store';

function Drawer() {
  const [tab, setTab] = useState<'agents' | 'events'>('agents');
  const liveAgents = useStore((s) => {
    const st = viewState(s);
    return st.agentIds.filter((id) => st.agents[id].live).length;
  });
  const eventCount = useStore((s) => viewState(s).count);
  const tabs = [
    { id: 'agents' as const, name: 'Agents', n: liveAgents },
    { id: 'events' as const, name: 'Events', n: eventCount },
  ];
  return (
    <section className="flex min-h-0 flex-[0.95_1_0] flex-col bg-white" data-testid="drawer">
      <div className="flex h-9 shrink-0 items-stretch gap-5 border-b border-ink-200 px-4" role="tablist">
        {tabs.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            aria-selected={tab === t.id}
            data-testid={`drawer-tab-${t.id}`}
            onClick={() => setTab(t.id)}
            className={`panel-title -mb-px flex items-center gap-1.5 border-b-2 transition-colors ${
              tab === t.id ? 'border-ink-800 !text-ink-900' : 'border-transparent hover:text-ink-700'
            }`}
          >
            {t.name}
            <span className="font-mono text-[0.72rem] font-normal tracking-normal text-ink-400">{t.n}</span>
          </button>
        ))}
      </div>
      <div className="min-h-0 flex-1">{tab === 'agents' ? <AgentCards /> : <EventFeed />}</div>
    </section>
  );
}

export default function App() {
  const init = useStore((s) => s.init);

  useEffect(() => {
    const params = new URLSearchParams(location.search);
    if (import.meta.env.DEV && params.has('fixture')) {
      // Dev only: load the hand-written worked_example trace into replay, no server needed.
      void import('./fixtures/worked_example.fixture.json')
        .then((mod) => useStore.getState().loadTraceData(mod.default as unknown as TraceFile))
        .then(init);
    } else {
      void init();
    }
  }, [init]);

  return (
    <div className="flex h-full min-w-[1180px] flex-col">
      <main className="grid min-h-0 flex-1 grid-cols-[40%_60%]">
        <ChatPanel />
        <section className="flex min-h-0 min-w-0 flex-col" data-testid="system-column">
          <StageStrip />
          <Timeline />
          <BoardTable />
          <Drawer />
        </section>
      </main>
      <Transport />
      <MetricsBar />
    </div>
  );
}
