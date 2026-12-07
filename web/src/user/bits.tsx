// Small visual pieces shared by the user view's components.
import { ASSISTANT_NAME } from '../components/Mentions';
import { personaColour } from '../components/ui';

/** "Alice" -> "A"; a numbered sender keeps its number so "Trader 1" and "Trader 10" differ: "T1", "T10". */
export function initials(name: string): string {
  const n = name.trim();
  const first = (Array.from(n)[0] ?? '?').toUpperCase();
  const num = /(\d{1,2})$/.exec(n);
  return num && num.index > 0 ? first + num[1] : first;
}

export function Avatar({ name, isAgent, size = 36 }: { name: string; isAgent: boolean; size?: number }) {
  const style = { width: size, height: size, borderRadius: Math.round(size * 0.24) };
  if (isAgent) {
    return (
      <span className="flex shrink-0 items-center justify-center bg-accent-600 text-white" style={style} aria-hidden>
        <svg width={size * 0.56} height={size * 0.56} viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round">
          <path d="M4 8v4M8 5v10M12 7v6M16 9v2" />
        </svg>
      </span>
    );
  }
  const label = initials(name);
  return (
    <span
      className="flex shrink-0 select-none items-center justify-center font-semibold text-white"
      style={{ ...style, background: personaColour(name), fontSize: Math.round(size * (label.length > 2 ? 0.32 : label.length > 1 ? 0.38 : 0.44)), letterSpacing: label.length > 1 ? '-0.02em' : undefined }}
      aria-hidden
    >
      {label}
    </span>
  );
}

export function AppBadge({ dark }: { dark?: boolean }) {
  return (
    <span
      className={`inline-flex h-[15px] shrink-0 items-center rounded-[3px] px-1 text-[10px] font-semibold leading-none tracking-wide ${
        dark ? 'bg-white/10 text-white/60' : 'bg-ink-100 text-ink-500'
      }`}
    >
      APP
    </span>
  );
}

export const displayName = (sender: string, isAgent: boolean) => (isAgent ? ASSISTANT_NAME : sender);

export function ThreadIcon({ size = 15 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d="M2.5 4.2c0-.9.7-1.7 1.7-1.7h7.6c1 0 1.7.8 1.7 1.7v5.1c0 .9-.7 1.7-1.7 1.7H8.3l-3 2.5V11h-1.1c-1 0-1.7-.8-1.7-1.7V4.2Z" />
      <path d="M5.3 5.8h5.4M5.3 8h3.4" />
    </svg>
  );
}
