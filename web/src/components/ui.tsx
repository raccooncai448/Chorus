// Small shared pieces: persona colours, labels, tags.
import type { ReactNode } from 'react';

/** Four muted persona colours, used in the chat only (SPEC 9.1). */
const PERSONA_COLOURS: Record<string, string> = {
  Alice: '#8a5a9e', // plum
  Bob: '#a17a22', // ochre
  Carol: '#3d8a6a', // green
  Dave: '#3f8496', // teal
};
const ORDER = Object.values(PERSONA_COLOURS);
/** The person in the user view: a neutral slate, distinct from the four personas. */
const USER_COLOUR = '#4f5d75';

export function personaColour(name: string): string {
  if (PERSONA_COLOURS[name]) return PERSONA_COLOURS[name];
  if (name === 'User') return USER_COLOUR;
  let h = 0;
  for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return ORDER[h % ORDER.length];
}

export const clip = (s: string, n: number) => (s.length > n ? s.slice(0, n - 1).trimEnd() + '…' : s);

/** Seconds since the chat's first event, e.g. "14.2 s". */
export const rel = (t: number, t0: number | null, digits = 1) => `${Math.max(0, t - (t0 ?? t)).toFixed(digits)} s`;

export function PanelHeader({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="flex h-9 shrink-0 items-center justify-between border-b border-ink-200 px-4">
      <h2 className="panel-title">{title}</h2>
      {children}
    </div>
  );
}

const PHASE_STYLE: Record<string, string> = {
  queued: 'bg-ink-100 text-ink-600',
  working: 'bg-accent-100 text-accent-700',
  correcting: 'bg-accent-100 text-accent-700',
  answered: 'bg-white text-ink-600 ring-1 ring-inset ring-ink-200',
  cancelled: 'bg-ink-100 text-ink-400',
  failed: 'bg-red-50 text-red-700',
  thinking: 'bg-accent-100 text-accent-700',
  tool: 'bg-accent-100 text-accent-700',
  submitting: 'bg-accent-600 text-white',
  idle: 'bg-white text-ink-500 ring-1 ring-inset ring-ink-200',
  retired: 'bg-ink-100 text-ink-400',
  crashed: 'bg-red-50 text-red-700',
};

export function PhasePill({ phase }: { phase: string }) {
  return (
    <span className={`inline-flex h-[1.35rem] items-center rounded-full px-2 text-[0.76rem] font-medium ${PHASE_STYLE[phase] ?? 'bg-ink-100 text-ink-600'}`}>
      {phase}
    </span>
  );
}
