import { useEffect, useMemo, useRef, useState } from 'react';
import { threadOrder, type Mark, type Track } from '../state/reducer';
import { usePlayhead, useStore, viewExtent, viewState } from '../state/store';
import { clip, PanelHeader } from './ui';

const GUTTER = 244; // label column
const PAD_R = 22;
const AXIS_H = 24;
const ROW_H = 30;
const BAR_H = 14;

const C = {
  accent: '#4c5bdc',
  accentDark: '#30399d',
  ink: '#17171c',
  grid: '#eeeef0',
  axis: '#9c9ca6',
  line: '#c8c8cf',
  red: '#dc2626',
  grey: '#71717c',
};

/** Axis scale: a round maximum just past the extent, and at most ~8 ticks. */
export function scaleFor(extent: number): { max: number; step: number } {
  const want = Math.max(extent, 5) * 1.04;
  const step = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600].find((s) => want / s <= 8) ?? 1200;
  return { max: Math.ceil(want / step - 1e-9) * step, step };
}

function MarkShape({ mark, x, y }: { mark: Mark; x: number; y: number }) {
  const common = { 'data-testid': `mark-${mark.kind}`, 'data-eid': mark.eid, 'data-t': mark.t } as const;
  const top = y - BAR_H / 2;
  switch (mark.kind) {
    case 'amend': // small diamond on the bar
      return (
        <g {...common}>
          <title>{mark.note}</title>
          <rect x={x - 4.2} y={y - 4.2} width={8.4} height={8.4} transform={`rotate(45 ${x} ${y})`} fill="#fff" stroke={C.ink} strokeWidth={1.6} />
        </g>
      );
    case 'fold': // small notch cut into the top of the bar
      return (
        <g {...common}>
          <title>{mark.note}</title>
          <path d={`M${x - 5} ${top - 1} L${x} ${top + 8} L${x + 5} ${top - 1} Z`} fill="#fff" stroke="#fff" strokeWidth={1} strokeLinejoin="round" />
          <path d={`M${x - 5} ${top - 1} L${x} ${top + 8} L${x + 5} ${top - 1}`} fill="none" stroke={C.accentDark} strokeWidth={1.2} strokeLinejoin="round" />
        </g>
      );
    case 'stale': // red cross
      return (
        <g {...common}>
          <title>{mark.note}</title>
          <circle cx={x} cy={y} r={9.5} fill="#fff" stroke={C.red} strokeWidth={1.2} />
          <path d={`M${x - 4.4} ${y - 4.4} L${x + 4.4} ${y + 4.4} M${x + 4.4} ${y - 4.4} L${x - 4.4} ${y + 4.4}`} stroke={C.red} strokeWidth={2.6} strokeLinecap="round" />
        </g>
      );
    case 'answer': // filled dot
      return (
        <g {...common}>
          <title>{mark.note}</title>
          <circle cx={x} cy={y} r={6} fill={C.ink} stroke="#fff" strokeWidth={1.6} />
        </g>
      );
    case 'correction': // ringed dot
      return (
        <g {...common}>
          <title>{mark.note}</title>
          <circle cx={x} cy={y} r={6.6} fill="#fff" stroke={C.ink} strokeWidth={1.8} />
          <circle cx={x} cy={y} r={2.8} fill={C.ink} />
        </g>
      );
    case 'end': // grey square
      return (
        <g {...common}>
          <title>{mark.note}</title>
          <rect x={x - 5.5} y={y - 5.5} width={11} height={11} rx={1.5} fill={C.grey} stroke="#fff" strokeWidth={1.4} />
        </g>
      );
  }
}

// Later marks draw on top; the refusal and the replies must never be hidden.
const Z: Record<Mark['kind'], number> = { fold: 0, amend: 1, end: 2, answer: 3, correction: 3, stale: 4 };

function Legend() {
  const item = (shape: JSX.Element, text: string) => (
    <span className="flex items-center gap-1.5">
      <svg width="16" height="14" viewBox="0 0 16 14" aria-hidden>
        {shape}
      </svg>
      {text}
    </span>
  );
  return (
    <div className="flex items-center gap-3.5 text-[0.74rem] text-ink-500" aria-hidden>
      {item(<rect x={1} y={3} width={14} height={8} rx={2} fill="url(#hatch)" stroke={C.line} />, 'queued')}
      {item(<rect x={1} y={3} width={14} height={8} rx={2} fill={C.accent} />, 'working')}
      {item(<rect x={4.6} y={3.6} width={6.8} height={6.8} transform="rotate(45 8 7)" fill="#fff" stroke={C.ink} strokeWidth={1.4} />, 'amended')}
      {item(
        <>
          <rect x={1} y={3} width={14} height={8} rx={2} fill={C.accent} />
          <path d="M4.5 2.5 L8 8 L11.5 2.5 Z" fill="#fff" />
        </>,
        'folded in',
      )}
      {item(<path d="M4 3 L12 11 M12 3 L4 11" stroke={C.red} strokeWidth={2.2} strokeLinecap="round" />, 'stale, refused')}
      {item(<circle cx={8} cy={7} r={4.6} fill={C.ink} />, 'answer')}
      {item(
        <>
          <circle cx={8} cy={7} r={4.8} fill="#fff" stroke={C.ink} strokeWidth={1.5} />
          <circle cx={8} cy={7} r={1.9} fill={C.ink} />
        </>,
        'correction',
      )}
      {item(<rect x={4} y={3} width={8} height={8} rx={1} fill={C.grey} />, 'ended')}
    </div>
  );
}

export default function Timeline() {
  const st = useStore(viewState);
  const extent = useStore(viewExtent);
  const selected = useStore((s) => s.selected);
  const select = useStore((s) => s.select);
  const playheadT = usePlayhead();
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(840);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    if (el.clientWidth) setWidth(el.clientWidth);
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => el.clientWidth && setWidth(el.clientWidth));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const rows = useMemo(() => threadOrder(st), [st.requests, st.requestIds]); // eslint-disable-line react-hooks/exhaustive-deps
  const empty = rows.length === 0;
  const { max, step } = scaleFor(extent);
  const plotW = Math.max(width - GUTTER - PAD_R, 100);
  const t0 = st.t0 ?? 0;
  const x = (t: number) => GUTTER + (Math.max(0, Math.min(t - t0, max)) / max) * plotW;
  const nRows = empty ? 3 : rows.length;
  const height = AXIS_H + nRows * ROW_H + 8;
  const ticks: number[] = [];
  for (let v = 0; v <= max + 1e-9; v += step) ticks.push(Math.round(v * 100) / 100);
  const head = Math.max(playheadT, t0);

  return (
    <section className="flex min-h-0 flex-[1.3_1_0] flex-col border-b border-ink-200 bg-white" data-testid="timeline">
      <PanelHeader title="Timeline">
        <Legend />
      </PanelHeader>
      <div ref={box} className="scroll-thin min-h-0 flex-1 overflow-y-auto overflow-x-hidden">
        <svg width={width} height={height} className="block select-none" role="img" aria-label="Request timeline">
          <defs>
            <pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
              <rect width="6" height="6" fill="#f7f7f8" />
              <line x1="0" y1="0" x2="0" y2="6" stroke="#b4b4bd" strokeWidth="2.4" />
            </pattern>
          </defs>

          {/* axis */}
          {ticks.map((v) => {
            const tx = GUTTER + (v / max) * plotW;
            return (
              <g key={v}>
                <line x1={tx} y1={AXIS_H - 4} x2={tx} y2={height} stroke={C.grid} strokeWidth={1} />
                <text x={tx} y={14} textAnchor="middle" fontSize={11} fill={empty ? C.line : C.axis} fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace">
                  {v}s
                </text>
              </g>
            );
          })}
          <line x1={0} y1={AXIS_H - 0.5} x2={width} y2={AXIS_H - 0.5} stroke={C.grid} />

          {empty &&
            [0, 1, 2].map((i) => {
              const y = AXIS_H + i * ROW_H + ROW_H / 2;
              return (
                <g key={i} data-testid="timeline-placeholder">
                  <rect x={16 + (i === 2 ? 14 : 0)} y={y - 5} width={[120, 96, 104][i]} height={10} rx={3} fill={C.grid} />
                  <rect x={GUTTER + plotW * [0, 0.05, 0.22][i]} y={y - BAR_H / 2} width={plotW * [0.55, 0.14, 0.12][i]} height={BAR_H} rx={3} fill={C.grid} />
                </g>
              );
            })}

          {rows.map(({ id, depth }, i) => {
            const r = st.requests[id];
            const tr: Track = st.tracks[id] ?? { id, segments: [], marks: [] };
            const y = AXIS_H + i * ROW_H + ROW_H / 2;
            const isSel = id === selected;
            const title = r.turns[0]?.text.replace(/^@(?:chorus|agent)\s+/i, '') ?? '';
            const ends = [...tr.segments.map((s) => s.to ?? Math.max(head, s.from)), ...tr.marks.map((m) => m.t)];
            const lastT = ends.length ? Math.max(...ends) : r.created_t;
            const marks = [...tr.marks].sort((a, b) => Z[a.kind] - Z[b.kind] || a.t - b.t);
            return (
              <g
                key={id}
                data-testid={`timeline-row-${r.label}`}
                data-selected={isSel || undefined}
                onClick={() => select(isSel ? null : id)}
                className="cursor-pointer"
              >
                <rect x={0} y={y - ROW_H / 2} width={width} height={ROW_H} fill={isSel ? '#eef1fd' : 'transparent'} />
                {isSel && <rect x={0} y={y - ROW_H / 2} width={3} height={ROW_H} fill={C.accent} />}
                {depth > 0 && <path d={`M${22} ${y - ROW_H / 2 + 3} V${y} H${32}`} fill="none" stroke={C.line} strokeWidth={1.4} />}
                <text x={16 + depth * 22} y={y + 4.5} fontSize={13} fontWeight={600} fill={C.ink} fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace">
                  {r.label}
                </text>
                <text x={16 + depth * 22 + 10 + r.label.length * 8} y={y + 4.5} fontSize={13} fill="#52525c">
                  {clip(title, depth > 0 ? 22 : 25)}
                </text>

                {/* lifeline from creation to the latest activity */}
                <line x1={x(r.created_t)} y1={y} x2={x(lastT)} y2={y} stroke={C.line} strokeWidth={1.5} />
                {tr.segments.map((s, k) => {
                  const x1 = x(s.from);
                  const x2 = x(s.to ?? Math.max(head, s.from));
                  if (x2 - x1 < 0.75) return null;
                  return s.kind === 'queued' ? (
                    <rect key={k} data-testid="bar-queued" x={x1} y={y - BAR_H / 2} width={x2 - x1} height={BAR_H} rx={3} fill="url(#hatch)" stroke={C.line} strokeWidth={1} />
                  ) : (
                    <rect key={k} data-testid="bar-working" x={x1} y={y - BAR_H / 2} width={x2 - x1} height={BAR_H} rx={3} fill={C.accent} />
                  );
                })}
                {marks.map((m) => (
                  <MarkShape key={`${m.kind}-${m.eid}`} mark={m} x={x(m.t)} y={y} />
                ))}
              </g>
            );
          })}

          {/* playhead */}
          {!empty && (
            <g data-testid="playhead" pointerEvents="none">
              <line x1={x(head)} y1={AXIS_H - 6} x2={x(head)} y2={height} stroke={C.ink} strokeWidth={1} opacity={0.55} />
              <path d={`M${x(head) - 4} ${AXIS_H - 9} L${x(head) + 4} ${AXIS_H - 9} L${x(head)} ${AXIS_H - 3} Z`} fill={C.ink} />
            </g>
          )}
        </svg>
      </div>
    </section>
  );
}
