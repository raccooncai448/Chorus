// The Lanes view: one horizontal bar per main agent on a shared time axis, growing live.
import { useEffect, useRef, useState, type CSSProperties, type MouseEvent } from 'react';
import { useUser } from '../store';
import {
  anyActive,
  axisTicks,
  currentSegment,
  extentOf,
  fmtSecs,
  fmtTick,
  isActive,
  laneEnd,
  laneRequest,
  lanesSummary,
  MARK_LABEL,
  orderedLanes,
  originOf,
  SEG_LABEL,
  segmentAt,
  segPhrase,
  timeByKind,
  type Lane,
  type LanesState,
  type MarkKind,
  type SegKind,
} from './fold';
import type { PanelTab } from './index';
import { chatNow, useLanes } from './store';
import './lanes.css';

/** Segment colours: checked as a set for colour-blind separation on white. Queued is a grey hatch. */
export const SEG_COLOR: Record<SegKind, string> = {
  queued: '#c8c8cf',
  thinking: '#5b6be0',
  tool: '#e0a019',
  writing: '#a83a8c',
  delegate: '#35b8c9',
  gate: '#2e8f57',
};
const MARK_COLOR: Record<MarkKind, string> = {
  posted: '#1f9d55',
  stale: '#dc2626',
  cancelled: '#52525c',
  stopped: '#dc2626',
  failed: '#dc2626',
  amended: '#26262d',
};
const SEG_ORDER: SegKind[] = ['queued', 'thinking', 'tool', 'writing', 'delegate', 'gate'];
const MARK_ORDER: MarkKind[] = ['posted', 'stale', 'stopped', 'cancelled', 'amended'];

const LABEL_W = 104;
const PAD_R = 22;
/** The axis never shows less than this many seconds, so the first moments do not fill the width. */
const MIN_SPAN = 10;

function rowHeight(n: number): number {
  if (n <= 6) return 26;
  if (n <= 14) return 20;
  if (n <= 28) return 16;
  if (n <= 40) return 14;
  return 12;
}

/** Re-render every animation frame while `running`. */
function useFrames(running: boolean) {
  const [, setFrame] = useState(0);
  useEffect(() => {
    if (!running) return;
    let id: number;
    const raf = typeof requestAnimationFrame === 'function';
    const tick = () => {
      setFrame((f) => f + 1);
      if (raf) id = requestAnimationFrame(tick);
    };
    if (raf) id = requestAnimationFrame(tick);
    else id = setInterval(tick, 100) as unknown as number;
    return () => (raf ? cancelAnimationFrame(id) : clearInterval(id));
  }, [running]);
}

function MarkShape({ kind, size }: { kind: MarkKind; size: number }) {
  const c = MARK_COLOR[kind];
  const ring = '0 0 0 1.5px #fff';
  if (kind === 'posted') return <span className="block rounded-full" style={{ width: size, height: size, background: c, boxShadow: ring }} />;
  if (kind === 'stale') return <span className="block rotate-45" style={{ width: size - 2, height: size - 2, background: c, boxShadow: ring }} />;
  if (kind === 'stopped') return <span className="block rounded-[1px]" style={{ width: 4, height: size + 6, background: c, boxShadow: ring }} />;
  if (kind === 'amended')
    return <span className="block" style={{ width: 0, height: 0, borderLeft: '3.5px solid transparent', borderRight: '3.5px solid transparent', borderTop: `5px solid ${c}` }} />;
  return <span className="block rounded-[1px]" style={{ width: size - 2, height: size - 2, background: c, boxShadow: ring }} />;
}

function Swatch({ kind }: { kind: SegKind }) {
  return <span className={`inline-block h-2 w-3.5 rounded-[2px] ${kind === 'queued' ? 'lanes-queued' : ''}`} style={kind === 'queued' ? undefined : { background: SEG_COLOR[kind] }} />;
}

function Legend() {
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 pb-2 text-[11px] leading-4 text-ink-500" data-testid="lanes-legend">
      {SEG_ORDER.map((k) => (
        <span key={k} className="inline-flex items-center gap-1.5 whitespace-nowrap">
          <Swatch kind={k} />
          {SEG_LABEL[k]}
        </span>
      ))}
      <span className="h-3 w-px bg-ink-200" aria-hidden />
      {MARK_ORDER.map((k) => (
        <span key={k} className="inline-flex items-center gap-1.5 whitespace-nowrap">
          <span className="flex h-3 w-3 items-center justify-center">
            <MarkShape kind={k} size={k === 'stopped' ? 6 : 8} />
          </span>
          {MARK_LABEL[k]}
        </span>
      ))}
    </div>
  );
}

interface Hover {
  id: string;
  /** Mouse x and the row's top/bottom, relative to the view. */
  x: number;
  top: number;
  bottom: number;
  /** Chat time under the cursor, or null over the label. */
  t: number | null;
}

function Tip({ fold, lane, hover, now, width, height }: { fold: LanesState; lane: Lane; hover: Hover; now: number; width: number; height: number }) {
  const o = originOf(fold);
  const cur = currentSegment(lane);
  const rid = laneRequest(lane);
  const req = rid ? fold.requests[rid] : undefined;
  const under = hover.t !== null ? segmentAt(lane, hover.t, now) : null;
  const W = 280;
  const below = hover.bottom + 190 < height || hover.top < 190;
  const style: CSSProperties = { width: W, left: Math.max(8, Math.min(hover.x + 14, width - W - 8)), ...(below ? { top: hover.bottom + 6 } : { bottom: height - hover.top + 6 }) };
  const marks = lane.markers.filter((m) => m.kind !== 'amended');
  return (
    <div className="pointer-events-none absolute z-20 rounded-lg border border-ink-200 bg-white px-3 py-2.5 text-[12px] leading-[17px] text-ink-600 shadow-lg" style={style} data-testid="lane-tip" role="tooltip">
      <div className="flex items-center gap-1.5">
        <span className="rounded-[4px] bg-ink-800 px-1.5 font-mono text-[11px] font-semibold leading-[18px] text-white">Agent {lane.id}</span>
        <span className="min-w-0 flex-1 truncate font-semibold text-ink-800">{lane.requester ? `${lane.requester}’s thread` : 'Thread'}</span>
      </div>
      {req && (
        <div className="mt-1.5 flex gap-1.5">
          <span className="h-[18px] shrink-0 rounded-[4px] bg-ink-100 px-1 font-mono text-[11px] font-semibold leading-[18px] text-ink-600">{req.label}</span>
          <span className="line-clamp-2 min-w-0 text-ink-700">{req.text}</span>
        </div>
      )}
      <div className="mt-1.5 flex items-center gap-1.5 font-medium text-ink-800">
        {cur ? (
          <>
            <Swatch kind={cur.kind} />
            <span className="min-w-0 flex-1 truncate">{segPhrase(cur)}</span>
            <span className="tabular-nums font-normal text-ink-500">{fmtSecs(now - cur.t0)}</span>
          </>
        ) : (
          <span className="text-ink-500">{lane.ended === 'crashed' ? 'Crashed' : lane.ended === 'retired' ? 'Retired' : 'Idle'}</span>
        )}
      </div>
      {under && under !== cur && (
        <div className="mt-0.5 flex items-center gap-1.5">
          <Swatch kind={under.kind} />
          <span className="min-w-0 flex-1 truncate">
            {segPhrase(under)} at {fmtSecs(under.t0 - o)}
          </span>
          <span className="tabular-nums text-ink-500">{fmtSecs((under.t1 ?? now) - under.t0)}</span>
        </div>
      )}
      <div className="mt-1.5 flex flex-wrap gap-x-2.5 gap-y-0.5 border-t border-ink-100 pt-1.5 text-[11.5px] tabular-nums text-ink-500">
        {timeByKind(lane, now)
          .filter((k) => k.secs >= 0.05)
          .map((k) => (
          <span key={k.kind} className="inline-flex items-center gap-1 whitespace-nowrap">
            <Swatch kind={k.kind} />
            {fmtSecs(k.secs)}
          </span>
        ))}
        {lane.subCalls > 0 && <span className="whitespace-nowrap">{lane.subCalls} sub-agent calls</span>}
      </div>
      {marks.length > 0 && (
        <div className="mt-1 space-y-px text-[11.5px] tabular-nums text-ink-500">
          {marks.slice(-4).map((m, i) => (
            <div key={i} className="flex items-center gap-1.5">
              <span className="flex h-3 w-3 items-center justify-center">
                <MarkShape kind={m.kind} size={m.kind === 'stopped' ? 5 : 7} />
              </span>
              <span className="min-w-0 flex-1 truncate">
                {MARK_LABEL[m.kind]}
                {m.kind === 'stopped' && m.note ? ` (${m.note})` : ''}
                {m.kind === 'stale' && m.note && m.note !== 'stale' ? ` (${m.note})` : ''}
              </span>
              <span>{fmtSecs(m.t - o)}</span>
            </div>
          ))}
        </div>
      )}
      <div className="mt-1 text-[11px] text-ink-400">Click to open the thread</div>
    </div>
  );
}

function LaneRow({ lane, h, o, span, now, onOpen, onHover }: { lane: Lane; h: number; o: number; span: number; now: number; onOpen: (rid: string) => void; onHover: (e: MouseEvent<HTMLElement>, lane: Lane) => void }) {
  const barH = h >= 20 ? h - 10 : h >= 14 ? h - 6 : h - 4;
  const top = (h - barH) / 2;
  const pct = (t: number) => `${(Math.max(0, t - o) / span) * 100}%`;
  const wid = (a: number, b: number) => `${(Math.max(0, b - a) / span) * 100}%`;
  const active = isActive(lane);
  const end = laneEnd(lane, now);
  const rid = laneRequest(lane);
  const small = h < 16;
  const dot = Math.max(7, Math.min(barH, 11));
  return (
    <button
      type="button"
      data-testid="lane"
      data-agent={lane.id}
      data-active={active || undefined}
      aria-label={`Agent ${lane.id}${lane.requester ? `, ${lane.requester}` : ''}`}
      onClick={() => rid && onOpen(rid)}
      onMouseMove={(e) => onHover(e, lane)}
      className="group flex w-full items-stretch text-left hover:bg-ink-50 focus-visible:bg-ink-50 focus-visible:outline-none"
      style={{ height: h }}
    >
      <span className={`flex shrink-0 items-center gap-1.5 pl-4 pr-2 ${small ? 'text-[10px]' : 'text-[11.5px]'}`} style={{ width: LABEL_W, lineHeight: `${h}px` }}>
        <span className={`shrink-0 font-mono font-semibold ${active ? 'text-ink-900' : 'text-ink-500'}`} style={{ minWidth: small ? 20 : 24 }}>
          {lane.id}
        </span>
        <span className={`min-w-0 flex-1 truncate ${active ? 'text-ink-700' : 'text-ink-500'}`}>{lane.requester}</span>
      </span>
      <span className="relative min-w-0 flex-1" style={{ marginRight: PAD_R }} data-track>
        {/* The agent's lifetime so far: a hairline that work stretches sit on. */}
        <span className="absolute h-px bg-ink-200" style={{ left: pct(lane.t0), width: wid(lane.t0, end), top: h / 2 }} />
        {lane.segments.map((g, i) => {
          const open = g.t1 === null;
          const t1 = g.t1 ?? Math.max(now, g.t0);
          return (
            <span
              key={i}
              data-testid="lane-seg"
              data-kind={g.kind}
              data-open={open || undefined}
              className={`absolute ${g.kind === 'queued' ? 'lanes-queued' : ''}`}
              style={{
                left: pct(g.t0),
                width: wid(g.t0, t1),
                minWidth: 2,
                top,
                height: barH,
                borderRadius: 2,
                background: g.kind === 'queued' ? undefined : SEG_COLOR[g.kind],
                // A hairline of surface between neighbouring fills.
                boxShadow: 'inset -1px 0 0 rgba(255,255,255,0.85)',
              }}
            >
              {open && g.kind !== 'queued' && <span className="lanes-head absolute right-0 top-0 h-full w-[3px] rounded-r-[2px] bg-white/70" />}
            </span>
          );
        })}
        {lane.markers.map((m, i) => (
          <span
            key={i}
            data-testid="lane-mark"
            data-kind={m.kind}
            className={`absolute flex items-center justify-center ${m.kind === 'posted' ? 'lanes-pop' : ''}`}
            style={m.kind === 'amended' ? { left: pct(m.t), top: Math.max(0, top - 4), transform: 'translateX(-50%)', zIndex: 2 } : { left: pct(m.t), top: h / 2, transform: 'translate(-50%, -50%)', zIndex: m.kind === 'posted' ? 1 : 2 }}
          >
            <MarkShape kind={m.kind} size={dot} />
          </span>
        ))}
      </span>
    </button>
  );
}

export default function LanesView({ onOpen }: { onOpen: (requestId: string) => void }) {
  const chatId = useUser((s) => s.chatId);
  const stored = useLanes((s) => s.fold);
  const anchor = useLanes((s) => s.anchor);
  const root = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<Hover | null>(null);
  // The fold follows the chat the store shows; anything else on screen would be the previous chat.
  const mine = stored.chatId === chatId;
  const active = mine && anyActive(stored);
  useFrames(active);

  if (!mine || Object.keys(stored.lanes).length === 0) {
    return (
      <div className="min-h-0 flex-1 px-5 pt-5" data-testid="lanes" data-empty>
        <p className="text-[13.5px] font-semibold leading-5 text-ink-700">No agents yet.</p>
        <p className="text-[13px] leading-5 text-ink-500">Each agent gets a lane here, drawn live as it thinks, runs tools and posts its answer.</p>
      </div>
    );
  }

  const fold = stored;
  const now = active ? chatNow(anchor) : fold.lastT;
  const lanes = orderedLanes(fold);
  const o = originOf(fold);
  const extent = extentOf(fold, now);
  const span = Math.max(MIN_SPAN, extent * 1.04);
  const ticks = axisTicks(span);
  const h = rowHeight(lanes.length);
  const hovered = hover ? fold.lanes[hover.id] : undefined;
  const box = root.current?.getBoundingClientRect();

  const onHover = (e: MouseEvent<HTMLElement>, lane: Lane) => {
    const r = root.current?.getBoundingClientRect();
    if (!r) return;
    const row = e.currentTarget.getBoundingClientRect();
    const track = e.currentTarget.querySelector('[data-track]')?.getBoundingClientRect();
    const t = track && track.width > 0 && e.clientX >= track.left ? o + ((e.clientX - track.left) / track.width) * span : null;
    setHover({ id: lane.id, x: e.clientX - r.left, top: row.top - r.top, bottom: row.bottom - r.top, t });
  };

  return (
    <div ref={root} className="relative flex min-h-0 flex-1 flex-col" data-testid="lanes" data-active={active || undefined}>
      <div className="flex items-baseline gap-2 px-4 pb-1.5 pt-3">
        {active && <span className="u-pulse h-1.5 w-1.5 shrink-0 self-center rounded-full bg-accent-500" aria-hidden />}
        <span className="text-[13px] font-semibold tabular-nums text-ink-800" data-testid="lanes-summary" aria-live="off">
          {lanesSummary(fold, now)}
        </span>
        <span className="ml-auto text-[11.5px] text-ink-400">seconds since the first message</span>
      </div>
      <Legend />
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto overflow-x-hidden border-t border-ink-100 pb-3" onMouseLeave={() => setHover(null)}>
        <div className="relative">
          {/* Axis: tick labels on top, hairlines through every lane. */}
          <div className="sticky top-0 z-10 h-[22px] bg-white/95" data-testid="lanes-axis">
            <div className="absolute inset-y-0" style={{ left: LABEL_W, right: PAD_R }}>
              {ticks.map((v) => (
                <span key={v} className="absolute bottom-[3px] -translate-x-1/2 text-[10.5px] tabular-nums leading-none text-ink-400" style={{ left: `${(v / span) * 100}%` }}>
                  {fmtTick(v, span)}
                </span>
              ))}
            </div>
          </div>
          <div className="pointer-events-none absolute bottom-0 top-[22px]" style={{ left: LABEL_W, right: PAD_R }} aria-hidden>
            {ticks.map((v) => (
              <span key={v} className={`absolute inset-y-0 w-px ${v === 0 ? 'bg-ink-200' : 'bg-ink-100'}`} style={{ left: `${(v / span) * 100}%` }} />
            ))}
            {active && <span className="absolute inset-y-0 w-px bg-accent-300" style={{ left: `${(Math.max(0, now - o) / span) * 100}%` }} data-testid="lanes-now" />}
          </div>
          <div className="relative" role="list" aria-label="Agent lanes">
            {lanes.map((l) => (
              <LaneRow key={l.id} lane={l} h={h} o={o} span={span} now={now} onOpen={onOpen} onHover={onHover} />
            ))}
          </div>
        </div>
      </div>
      {hover && hovered && box && <Tip fold={fold} lane={hovered} hover={hover} now={now} width={box.width} height={box.height} />}
    </div>
  );
}

/** The Activity panel's tab bar. */
export function LanesTabs({ tab, onChange }: { tab: PanelTab; onChange: (t: PanelTab) => void }) {
  const tabs: { id: PanelTab; name: string }[] = [
    { id: 'agents', name: 'Agents' },
    { id: 'lanes', name: 'Lanes' },
  ];
  return (
    <div className="flex shrink-0 gap-4 border-b border-ink-200 px-4" role="tablist" aria-label="Activity views" data-testid="activity-tabs">
      {tabs.map((t) => (
        <button
          key={t.id}
          type="button"
          role="tab"
          aria-selected={tab === t.id}
          data-testid={`activity-tab-${t.id}`}
          onClick={() => onChange(t.id)}
          className={`-mb-px border-b-2 pb-1.5 pt-2 text-[13px] font-semibold ${tab === t.id ? 'border-accent-500 text-ink-900' : 'border-transparent text-ink-500 hover:text-ink-800'}`}
        >
          {t.name}
        </button>
      ))}
    </div>
  );
}
