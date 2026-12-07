import { inFlight, medianFirstReply, shareWithoutModel } from '../state/reducer';
import { useStore, viewScenario, viewState } from '../state/store';

const secs = (v: number | null | undefined) => (v === null || v === undefined ? '—' : `${v.toFixed(1)} s`);

function Metric({ id, label, value, tone, title }: { id: string; label: string; value: string; tone?: 'bad' | 'muted'; title?: string }) {
  return (
    <div className="flex items-baseline gap-2 whitespace-nowrap" title={title} data-testid={`metric-${id}`}>
      <span className="text-[0.76rem] text-ink-500">{label}</span>
      <span className={`font-mono text-[0.93rem] font-semibold ${tone === 'bad' ? 'text-red-600' : tone === 'muted' ? 'text-ink-300' : 'text-ink-900'}`}>{value}</span>
    </div>
  );
}

export default function MetricsBar() {
  const st = useStore(viewState);
  const scenario = useStore(viewScenario);
  const info = useStore((s) => s.scenarios.find((x) => x.name === viewScenario(s)));
  // A mock run at speed N plays N times faster than the simulator's clock: show the simulated
  // baselines on the run's own clock so they compare with the measured median beside them.
  const speed = useStore((s) => (s.tab === 'live' && s.live.mode === 'mock' && s.live.chatId ? s.live.speed || 1 : 1));
  const scaled = (v: number | null | undefined) => (v === null || v === undefined ? v : v / speed);
  const atSpeed = speed !== 1 ? ` (at ${speed}x)` : '';
  const empty = st.count === 0;
  const share = shareWithoutModel(st);
  const m = (v: string, on = true): { value: string; tone?: 'muted' } => (empty || !on ? { value: '—', tone: 'muted' } : { value: v });
  const sep = <span className="h-4 w-px bg-ink-200" />;

  return (
    <footer className="flex h-10 shrink-0 items-center gap-5 border-t border-ink-200 bg-ink-50 px-4" data-testid="metrics-bar">
      <Metric id="in-flight" label="In flight" {...m(String(inFlight(st)))} title="Requests that still owe a reply" />
      {sep}
      <Metric id="median" label="Median first reply" {...m(secs(medianFirstReply(st)))} title="Median time from a request's creation to its first reply, so far in this run" />
      {sep}
      <Metric
        id="serial"
        label="Scenario serial"
        {...m(secs(scaled(info?.serial_baseline_median_s)), !!info)}
        title={scenario ? `Simulated median first reply for ${scenario} with one work slot${atSpeed}` : undefined}
      />
      <Metric
        id="concurrent"
        label="concurrent"
        {...m(secs(scaled(info?.concurrent_median_s)), !!info)}
        title={scenario ? `Simulated median first reply for ${scenario} with concurrent threads${atSpeed}` : undefined}
      />
      {sep}
      <Metric
        id="stale"
        label="Stale refused"
        value={empty ? '—' : String(st.counts.stale)}
        tone={empty ? 'muted' : st.counts.stale > 0 ? 'bad' : undefined}
        title="Answers the gate refused because the request had changed"
      />
      {sep}
      <Metric id="corrections" label="Corrections" {...m(String(st.counts.corrections))} title="Replacement answers posted after an amendment" />
      {sep}
      <Metric
        id="no-model"
        label="Routed without a model call"
        {...m(share === null ? '—' : `${Math.round(share * 100)}%`)}
        title={`${st.counts.classified} classified: ${Object.entries(st.counts.byMethod)
          .map(([k, v]) => `${v} ${k}`)
          .join(', ')}`}
      />
    </footer>
  );
}
