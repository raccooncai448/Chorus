// Pure logic for the user view (`/chat`): who gets a row header, what counts as
// "for you", what is still unread, and what the tab title says.
import { ASSISTANT_NAME, mentionsName, USER_NAME } from '../components/Mentions';
import type { ChatThreads, UIState } from '../state/reducer';
import type { Message } from '../state/types.gen';

export const ME = USER_NAME;

/** Consecutive messages from one sender collapse under one header within this gap. */
export const GROUP_GAP_MS = 5 * 60 * 1000;

export interface MainRow {
  seq: number;
  /** True when the row shows avatar, name and time; false when it tucks under the row above. */
  head: boolean;
}

/**
 * Decide which main-chat rows start a new group. A row collapses under the one
 * above when the sender is the same, the two are close in time, and the row
 * above has no reply thread hanging off it (a thread toggle ends a group).
 */
export function groupRows(st: UIState, threads: ChatThreads, timeOf: (seq: number) => number, gapMs = GROUP_GAP_MS): MainRow[] {
  const out: MainRow[] = [];
  let prev: Message | null = null;
  for (const seq of threads.main) {
    const m = st.messages[seq];
    const joins =
      prev !== null &&
      prev.sender === m.sender &&
      prev.is_agent === m.is_agent &&
      !threads.replies[prev.seq] &&
      m.reply_to === null &&
      timeOf(seq) - timeOf(prev.seq) <= gapMs;
    out.push({ seq, head: !joins });
    prev = m;
  }
  return out;
}

export interface Attention {
  seq: number;
  /** `mention`: someone wrote @User. `reply`: the agent answered a request User made. */
  kind: 'mention' | 'reply';
  /** The host message whose thread holds this message, or null for a main-chat row. */
  host: number | null;
}

/** Every message that deserves User's attention, in seq order. */
export function attention(st: UIState, threads: ChatThreads): Attention[] {
  const hostOf: Record<number, number> = {};
  for (const [host, seqs] of Object.entries(threads.replies)) for (const s of seqs) hostOf[s] = Number(host);
  const out: Attention[] = [];
  for (const seq of st.seqs) {
    const m = st.messages[seq];
    const host = hostOf[seq] ?? null;
    if (!m.is_agent && m.sender === ME) continue;
    if (mentionsName(m.text, ME)) {
      out.push({ seq, kind: 'mention', host });
      continue;
    }
    if (!m.is_agent || m.reply_kind === 'cancel_ack') continue;
    const requester = m.request_id ? st.requests[m.request_id]?.requester : undefined;
    const hostSender = host !== null ? st.messages[host]?.sender : undefined;
    if (requester === ME || (requester === undefined && hostSender === ME)) out.push({ seq, kind: 'reply', host });
  }
  return out;
}

export const unreadOf = (items: Attention[], read: Record<number, true>) => items.filter((a) => !read[a.seq]);

/** Host message seq -> how many unread items sit in its thread. */
export function threadUnread(unread: Attention[]): Record<number, number> {
  const out: Record<number, number> = {};
  for (const a of unread) if (a.host !== null) out[a.host] = (out[a.host] ?? 0) + 1;
  return out;
}

/** The tab title: the unread count shows only while the tab is hidden. */
export const titleFor = (unread: number, hidden: boolean) => (hidden && unread > 0 ? `(${unread}) Chorus` : 'Chorus');

/** Wall-clock time of day, e.g. "10:42 AM". */
export function clock(ms: number): string {
  if (!Number.isFinite(ms)) return '';
  return new Date(ms).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
}

export const firstLine = (text: string, max = 90) => {
  const line = text.trim().split('\n')[0] ?? '';
  return line.length > max ? line.slice(0, max - 1).trimEnd() + '…' : line;
};

/** What the toast for an attention item says. */
export function toastText(m: Message, kind: Attention['kind']): { title: string; body: string } {
  const who = m.is_agent ? ASSISTANT_NAME : m.sender;
  return { title: kind === 'mention' ? `${who} mentioned you` : `${who} replied to you`, body: firstLine(m.text) };
}

export const replyCount = (n: number) => (n === 1 ? '1 reply' : `${n} replies`);
export const newReplyCount = (n: number) => (n === 1 ? '1 new reply' : `${n} new replies`);

/**
 * Slack's typing line: "Alice is typing…", "Alice and Bob are typing…",
 * "Alice, Bob and Chorus are typing…"; four or more are "Several people are typing…".
 */
export function typingLine(names: string[]): string {
  if (names.length === 0) return '';
  if (names.length === 1) return `${names[0]} is typing…`;
  if (names.length === 2) return `${names[0]} and ${names[1]} are typing…`;
  if (names.length === 3) return `${names[0]}, ${names[1]} and ${names[2]} are typing…`;
  return 'Several people are typing…';
}

/** Who the typing line names: co-workers in the order they started, the assistant last. */
export function typists(typing: Record<string, number>, assistantWorking: boolean): string[] {
  const names = Object.keys(typing).filter((n) => n !== ASSISTANT_NAME);
  return assistantWorking ? [...names, ASSISTANT_NAME] : names;
}
