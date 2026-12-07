import { useMemo } from 'react';
import { duration, ticks as ticksOf } from '../state/replay';
import { SPEEDS_REPLAY, SPEEDS_RUN, useNow, useStore } from '../state/store';

const Icon = {
  play: <path d="M4 2.5 L12 7.5 L4 12.5 Z" fill="currentColor" />,
  pause: <path d="M4 2.5 H6.6 V12.5 H4 Z M8.4 2.5 H11 V12.5 H8.4 Z" fill="currentColor" />,
  back: <path d="M3 2.5 H5 V12.5 H3 Z M12 2.5 L5.8 7.5 L12 12.5 Z" fill="currentColor" />,
  fwd: <path d="M10 2.5 H12 V12.5 H10 Z M3 2.5 L9.2 7.5 L3 12.5 Z" fill="currentColor" />,
};
const Glyph = ({ d }: { d: JSX.Element }) => (
  <svg width="15" height="15" viewBox="0 0 15 15" aria-hidden>
    {d}
  </svg>
);

function TabToggle() {
  const tab = useStore((s) => s.tab);
  const setTab = useStore((s) => s.setTab);
  return (
    <div className="flex h-8 shrink-0 rounded-md bg-ink-100 p-0.5" role="tablist" aria-label="Source">
      {(['live', 'replay'] as const).map((t) => (
        <button
          key={t}
          type="button"
          role="tab"
          aria-selected={tab === t}
          data-testid={`tab-${t}`}
          onClick={() => setTab(t)}
          className={`w-[4.2rem] rounded text-[0.87rem] font-medium transition-colors ${tab === t ? 'bg-white text-ink-900 shadow-sm' : 'text-ink-500 hover:text-ink-800'}`}
        >
          {t === 'live' ? 'Run' : 'Replay'}
        </button>
      ))}
    </div>
  );
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="flex shrink-0 items-center gap-2 text-[0.8rem] text-ink-500">
      {label}
      {children}
    </label>
  );
}

function RunControls() {
  const form = useStore((s) => s.form);
  const setForm = useStore((s) => s.setForm);
  const scenarios = useStore((s) => s.scenarios);
  const liveAvailable = useStore((s) => s.config?.live_available ?? false);
  const run = useStore((s) => s.runScenario);
  const live = useStore((s) => s.live);
  const now = useNow();

  const st = live.state;
  const status = live.starting ? 'starting' : !live.chatId ? 'idle' : st.run?.finished ? 'finished' : st.run ? 'running' : 'open';
  const elapsed = Math.max(0, (status === 'finished' ? st.now : now) - (st.t0 ?? now));
  const info = scenarios.find((s) => s.name === form.scenario);
  const liveBlocked = form.mode === 'live' && info !== undefined && !info.live_ok;

  return (
    <>
      <Field label="Scenario">
        <select
          data-testid="scenario-select"
          className="ctl w-[12.5rem]"
          value={form.scenario}
          onChange={(e) => setForm({ scenario: e.target.value })}
          title={info?.description}
        >
          {scenarios.length === 0 && <option value="">no scenarios</option>}
          {scenarios.map((s) => (
            <option key={s.name} value={s.name}>
              {s.name}
            </option>
          ))}
        </select>
      </Field>
      <Field label="Mode">
        <select data-testid="mode-select" className="ctl w-[9.5rem]" value={form.mode} onChange={(e) => setForm({ mode: e.target.value as 'mock' | 'live' })}>
          <option value="mock">Mock (scripted)</option>
          <option value="live" disabled={!liveAvailable}>
            {liveAvailable ? 'Live (Claude)' : 'Live (no key)'}
          </option>
        </select>
      </Field>
      <Field label="Speed">
        <select
          data-testid="speed-select"
          className="ctl w-[4.2rem]"
          value={form.speed}
          disabled={form.mode !== 'mock'}
          onChange={(e) => setForm({ speed: Number(e.target.value) })}
          title="Mock runs only: divides the scenario's message times and step durations"
        >
          {SPEEDS_RUN.map((s) => (
            <option key={s} value={s}>
              {s}×
            </option>
          ))}
        </select>
      </Field>
      <label className="flex shrink-0 cursor-pointer items-center gap-2 text-[0.87rem] text-ink-700" title="Run with one work slot: the same code, answering one thread at a time">
        <input
          type="checkbox"
          data-testid="serial-checkbox"
          className="h-4 w-4 accent-[#3b47c4]"
          checked={form.serial}
          onChange={(e) => setForm({ serial: e.target.checked })}
        />
        Serial baseline
      </label>
      <button
        type="button"
        data-testid="run-button"
        className="btn btn-primary w-[4.6rem] shrink-0"
        disabled={!form.scenario || live.starting || liveBlocked}
        onClick={() => void run()}
        title={liveBlocked ? 'This scenario is mock-only' : undefined}
      >
        <Glyph d={Icon.play} />
        Run
      </button>
      <div
        data-testid="run-status"
        data-status={status}
        className="ml-auto flex min-w-0 items-center gap-2 truncate text-[0.87rem] text-ink-500"
      >
        {status === 'starting' && 'Starting…'}
        {status === 'running' && (
          <>
            <span className="h-2 w-2 shrink-0 animate-pulse rounded-full bg-accent-500" />
            <span className="truncate">
              {live.scenario ? `Running ${live.scenario}` : 'Chat open'}
              {live.serial ? ', serial' : ''}
            </span>
            <span className="font-mono text-ink-700">{elapsed.toFixed(1)} s</span>
          </>
        )}
        {status === 'finished' && (
          <>
            <span className="h-2 w-2 shrink-0 rounded-full bg-ink-400" />
            <span className="truncate">
              Finished {live.scenario}
              {live.serial ? ', serial' : ''} in
            </span>
            <span className="font-mono text-ink-700">{elapsed.toFixed(1)} s</span>
          </>
        )}
        {status === 'open' && (
          <>
            <span className="h-2 w-2 shrink-0 rounded-full bg-accent-500" />
            Open chat
          </>
        )}
      </div>
    </>
  );
}

function ReplayControls() {
  const r = useStore((s) => s.replay);
  const traces = useStore((s) => s.traces);
  const loadTrace = useStore((s) => s.loadTrace);
  const play = useStore((s) => s.play);
  const pause = useStore((s) => s.pause);
  const step = useStore((s) => s.step);
  const seekPos = useStore((s) => s.seekPos);
  const setSpeed = useStore((s) => s.setReplaySpeed);
  const setPauseOnStale = useStore((s) => s.setPauseOnStale);

  const total = useMemo(() => duration(r.events), [r.events]);
  const marks = useMemo(() => ticksOf(r.events), [r.events]);
  const loaded = r.events.length > 0;
  const names = traces.map((t) => t.name);
  const extra = r.trace && !names.includes(r.trace.name) ? [r.trace.name] : [];

  return (
    <>
      <Field label="Trace">
        <select
          data-testid="trace-select"
          className="ctl w-[13.5rem]"
          value={r.trace?.name ?? ''}
          onChange={(e) => e.target.value && void loadTrace(e.target.value)}
        >
          <option value="" disabled>
            {traces.length || extra.length ? 'Pick a trace' : 'no traces'}
          </option>
          {[...extra, ...names].map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
      </Field>
      <div className="flex shrink-0 items-center gap-1">
        <button type="button" data-testid="replay-step-back" className="btn w-8 px-0" disabled={!loaded || r.index === 0} onClick={() => step(-1)} title="Step back one event" aria-label="Step back">
          <Glyph d={Icon.back} />
        </button>
        <button
          type="button"
          data-testid="replay-play"
          data-playing={r.playing || undefined}
          className="btn btn-primary w-10 px-0"
          disabled={!loaded}
          onClick={() => (r.playing ? pause() : play())}
          title={r.playing ? 'Pause' : 'Play'}
          aria-label={r.playing ? 'Pause' : 'Play'}
        >
          <Glyph d={r.playing ? Icon.pause : Icon.play} />
        </button>
        <button type="button" data-testid="replay-step-fwd" className="btn w-8 px-0" disabled={!loaded || r.index >= r.events.length} onClick={() => step(1)} title="Step forward one event" aria-label="Step forward">
          <Glyph d={Icon.fwd} />
        </button>
      </div>
      <select data-testid="replay-speed" aria-label="Playback speed" className="ctl w-[4.6rem] shrink-0" value={r.speed} onChange={(e) => setSpeed(Number(e.target.value))}>
        {SPEEDS_REPLAY.map((s) => (
          <option key={s} value={s}>
            {s}×
          </option>
        ))}
      </select>

      <div className="relative h-8 min-w-[8rem] flex-1">
        {/* track, progress and ticks sit behind the native range input */}
        <div className="pointer-events-none absolute inset-x-[7px] top-1/2 h-1 -translate-y-1/2 rounded-full bg-ink-200">
          <div className="h-full rounded-full bg-ink-500" style={{ width: `${total ? (Math.min(r.pos, total) / total) * 100 : 0}%` }} />
        </div>
        <div className="pointer-events-none absolute inset-x-[7px] inset-y-0">
          {total > 0 &&
            marks.map((m) => (
              <span
                key={m.eid}
                data-testid={m.kind === 'stale' ? 'tick-stale' : 'tick-reply'}
                className={`absolute top-1/2 -translate-x-1/2 -translate-y-1/2 rounded-sm ${m.kind === 'stale' ? 'z-10 h-[1.1rem] w-[3px] bg-red-600' : 'h-3 w-[2px] bg-ink-700'}`}
                style={{ left: `${(m.pos / total) * 100}%` }}
              />
            ))}
        </div>
        <input
          type="range"
          data-testid="scrubber"
          aria-label="Replay position"
          className="scrubber absolute inset-x-0 top-1/2 -translate-y-1/2"
          min={0}
          max={total || 1}
          step={0.01}
          value={Math.min(r.pos, total)}
          disabled={!loaded}
          onChange={(e) => {
            // A range input snaps to its step, so its largest value can fall just short of the
            // trace's end: within one step of the end means the end.
            const v = Number(e.target.value);
            seekPos(v >= total - 0.0101 ? total : v);
          }}
        />
      </div>

      <span data-testid="replay-time" className="w-[7.6rem] shrink-0 whitespace-nowrap text-right font-mono text-[0.87rem] text-ink-700">
        {r.pos.toFixed(1)} <span className="text-ink-400">/ {total.toFixed(1)} s</span>
      </span>
      <label className="flex shrink-0 cursor-pointer items-center gap-2 text-[0.87rem] text-ink-700" title="Playback stops when the gate refuses a stale answer">
        <input
          type="checkbox"
          data-testid="pause-on-stale"
          className="h-4 w-4 accent-[#3b47c4]"
          checked={r.pauseOnStale}
          onChange={(e) => setPauseOnStale(e.target.checked)}
        />
        Pause on stale
      </label>
    </>
  );
}

export default function Transport() {
  const tab = useStore((s) => s.tab);
  const error = useStore((s) => s.error);
  const clearError = useStore((s) => s.clearError);
  return (
    <div className="relative flex h-12 shrink-0 items-center gap-4 border-t border-ink-200 bg-white px-4" data-testid="transport">
      <TabToggle />
      <span className="h-5 w-px shrink-0 bg-ink-200" />
      {tab === 'live' ? <RunControls /> : <ReplayControls />}
      {error && (
        <div role="status" data-testid="error-toast" className="absolute bottom-[3.4rem] right-4 z-20 flex max-w-[34rem] items-center gap-3 rounded-md bg-ink-800 py-2 pl-3 pr-2 text-[0.87rem] text-white shadow-lg">
          <span className="min-w-0 truncate">{error}</span>
          <button type="button" className="rounded px-1.5 text-ink-300 hover:bg-white/10 hover:text-white" onClick={clearError} aria-label="Dismiss">
            ✕
          </button>
        </div>
      )}
    </div>
  );
}
