import { memo, useEffect, useMemo, useRef } from 'react';
import { describe } from '../state/describe';
import { useStore } from '../state/store';
import type { ChorusEvent } from '../state/types.gen';

const METHOD_STYLE: Record<string, string> = {
  rule: 'bg-ink-100 text-ink-600',
  oracle: 'bg-ink-100 text-ink-600',
  model: 'bg-accent-50 text-accent-700 ring-1 ring-inset ring-accent-200',
  // The two fallbacks are tagged loudly: nothing actually understood the message.
  heuristic: 'bg-ink-800 text-white',
  default: 'bg-ink-800 text-white',
};

const Line = memo(function Line({
  ev,
  t0,
  caption,
  tone,
  method,
  state,
  index,
  onSeek,
}: {
  ev: ChorusEvent;
  t0: number;
  caption: string;
  tone: 'normal' | 'bad';
  method: string | undefined;
  state: 'past' | 'current' | 'future';
  index: number;
  onSeek: ((index: number) => void) | undefined;
}) {
  const onClick = onSeek ? () => onSeek(index + 1) : undefined;
  return (
    <div
      data-testid="event-line"
      data-eid={ev.eid}
      data-type={ev.type}
      data-current={state === 'current' || undefined}
      onClick={onClick}
      className={`flex h-[1.65rem] items-center gap-3 border-l-[3px] pl-[0.8rem] pr-4 text-[0.82rem] ${onClick ? 'cursor-pointer hover:bg-ink-50' : ''} ${
        state === 'current' ? 'border-accent-500 bg-accent-50' : 'border-transparent'
      } ${state === 'future' ? 'opacity-35' : ''}`}
    >
      <span className="w-[3.4rem] shrink-0 text-right font-mono text-[0.76rem] text-ink-400">{(ev.t - t0).toFixed(2)}</span>
      <span className="w-[4.9rem] shrink-0 truncate font-mono text-[0.76rem] text-ink-500">{ev.actor}</span>
      <span className="w-[9.2rem] shrink-0 truncate font-mono text-[0.76rem] text-ink-500">{ev.type}</span>
      <span className={`min-w-0 truncate ${tone === 'bad' ? 'font-medium text-red-700' : 'text-ink-800'}`}>{caption}</span>
      {method && (
        <span data-testid="method-tag" data-method={method} className={`tag shrink-0 ${METHOD_STYLE[method] ?? METHOD_STYLE.rule}`}>
          {method}
        </span>
      )}
    </div>
  );
});

export default function EventFeed() {
  const replay = useStore((s) => s.tab === 'replay');
  const events = useStore((s) => (s.tab === 'replay' ? s.replay.events : s.live.events));
  const index = useStore((s) => (s.tab === 'replay' ? s.replay.index : s.live.events.length));
  const replayLabels = useStore((s) => s.replay.labels);
  const liveRequests = useStore((s) => s.live.state.requests);
  const seekIndex = useStore((s) => s.seekIndex);
  const scroller = useRef<HTMLDivElement>(null);

  const lines = useMemo(() => {
    const label = (rid: string) => (replay ? replayLabels[rid] : liveRequests[rid]?.label) ?? rid;
    return events.map((ev) => ({ ev, d: describe(ev, label) }));
  }, [events, replay, replayLabels, liveRequests]);

  // Newest last, auto-scrolling: keep the current event in view.
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    if (!replay) {
      el.scrollTop = el.scrollHeight;
      return;
    }
    const row = el.querySelector<HTMLElement>('[data-current]');
    if (!row) {
      el.scrollTop = 0;
      return;
    }
    const top = row.offsetTop;
    if (top < el.scrollTop + 28 || top + row.offsetHeight > el.scrollTop + el.clientHeight - 28) {
      el.scrollTop = Math.max(0, top - el.clientHeight + row.offsetHeight + 56);
    }
  }, [index, replay, events]);

  if (!events.length) {
    return (
      <div className="flex h-full items-center justify-center text-[0.87rem] text-ink-400" data-testid="events-empty">
        No events yet. Every state change in the system shows up here.
      </div>
    );
  }
  const t0 = events[0].t;

  return (
    <div ref={scroller} className="scroll-thin relative h-full overflow-y-auto py-1" data-testid="event-feed">
      {lines.map(({ ev, d }, i) => (
        <Line
          key={ev.eid}
          ev={ev}
          t0={t0}
          caption={d.caption}
          tone={d.tone}
          method={d.method}
          state={!replay ? 'past' : i === index - 1 ? 'current' : i < index ? 'past' : 'future'}
          index={i}
          onSeek={replay ? seekIndex : undefined}
        />
      ))}
    </div>
  );
}
