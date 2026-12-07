// Slack-style mentions: the one tokenizer for `@agent` / `@<Persona>` and the chip that renders them.
import { Fragment } from 'react';
import { PERSONAS } from '../state/store';

/** Everything that can be mentioned, in menu order: the agent first, then the personas. */
export const MENTION_NAMES: readonly string[] = ['agent', ...PERSONAS];

export type MentionPart = { kind: 'text'; text: string } | { kind: 'mention'; text: string; name: string };

// Word-bounded on both sides, so `a@agent.com`, `@@agent` and `@agents` are left alone.
const MENTION_RE = new RegExp(`(?<![\\w@])@(${MENTION_NAMES.join('|')})(?!\\w)`, 'gi');

/** Split text into plain runs and known mentions. `name` is the canonical spelling. */
export function tokenizeMentions(text: string): MentionPart[] {
  const parts: MentionPart[] = [];
  let last = 0;
  for (const m of text.matchAll(MENTION_RE)) {
    const at = m.index;
    if (at > last) parts.push({ kind: 'text', text: text.slice(last, at) });
    const name = MENTION_NAMES.find((n) => n.toLowerCase() === m[1].toLowerCase()) ?? m[1];
    parts.push({ kind: 'mention', text: m[0], name });
    last = at + m[0].length;
  }
  if (last < text.length) parts.push({ kind: 'text', text: text.slice(last) });
  return parts;
}

/** Message text with its mentions drawn as chips. */
export function MentionText({ text }: { text: string }) {
  return (
    <>
      {tokenizeMentions(text).map((p, i) =>
        p.kind === 'mention' ? (
          <span key={i} data-testid="mention" data-name={p.name} className="mention">
            {p.text}
          </span>
        ) : (
          <Fragment key={i}>{p.text}</Fragment>
        ),
      )}
    </>
  );
}

/**
 * The `@token` being typed at the caret, if any: an `@` at the start of the text or after
 * whitespace, followed only by word characters up to the caret.
 */
export function mentionTokenAt(text: string, caret: number): { start: number; query: string } | null {
  const m = /(?:^|\s)@(\w*)$/.exec(text.slice(0, caret));
  if (!m) return null;
  return { start: caret - m[1].length - 1, query: m[1] };
}

/** Names whose start matches the query, case-insensitively, in menu order. */
export const matchMentions = (query: string) => MENTION_NAMES.filter((n) => n.toLowerCase().startsWith(query.toLowerCase()));
