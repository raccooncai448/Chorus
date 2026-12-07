// Slack-style mentions: the one tokenizer for `@Chorus` (alias `@agent`) / `@<Persona>` and the chip that renders them.
import { Fragment } from 'react';
import { personaColour } from './ui';

/** The simulated co-workers. */
export const PERSONAS = ['Alice', 'Bob', 'Carol', 'Dave'] as const;

/** The person using the chat. */
export const USER_NAME = 'User';

/** What people call the assistant. On the wire its sender is still `agent`. */
export const ASSISTANT_NAME = 'Chorus';
/** The legacy way to mention the assistant: still a mention, never offered in the menu. */
export const ASSISTANT_ALIAS = 'agent';

/** Everything that can be mentioned, in menu order: the assistant first, then the personas, then User. */
export const MENTION_NAMES: readonly string[] = [ASSISTANT_NAME, ...PERSONAS, USER_NAME];

/** Does this text @-mention `name` (a known mention name)? */
export const mentionsName = (text: string, name: string) =>
  tokenizeMentions(text).some((p) => p.kind === 'mention' && p.name === name);

export type MentionPart = { kind: 'text'; text: string } | { kind: 'mention'; text: string; name: string };

// Word-bounded on both sides, so `a@agent.com`, `@@agent` and `@agents` are left alone.
const MENTION_RE = new RegExp(`(?<![\\w@])@(${[...MENTION_NAMES, ASSISTANT_ALIAS].join('|')})(?!\\w)`, 'gi');

const canonical = (raw: string) => {
  const lower = raw.toLowerCase();
  if (lower === ASSISTANT_ALIAS) return ASSISTANT_NAME;
  return MENTION_NAMES.find((n) => n.toLowerCase() === lower) ?? raw;
};

/** Does this text @-mention the assistant, as `@Chorus` or `@agent`? */
export const mentionsAssistant = (text: string) => mentionsName(text, ASSISTANT_NAME);

/** Split text into plain runs and known mentions. `name` is the canonical spelling (`@agent` is Chorus). */
export function tokenizeMentions(text: string): MentionPart[] {
  const parts: MentionPart[] = [];
  let last = 0;
  for (const m of text.matchAll(MENTION_RE)) {
    const at = m.index;
    if (at > last) parts.push({ kind: 'text', text: text.slice(last, at) });
    parts.push({ kind: 'mention', text: m[0], name: canonical(m[1]) });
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
export const matchMentions = (query: string, names: readonly string[] = MENTION_NAMES) =>
  names.filter((n) => n.toLowerCase().startsWith(query.toLowerCase()));

/** The autocomplete list shown above a composer while an `@token` is being typed. */
export function MentionMenu({
  options,
  active,
  onHover,
  onPick,
}: {
  options: readonly string[];
  active: number;
  onHover: (i: number) => void;
  onPick: (name: string) => void;
}) {
  return (
    <ul
      data-testid="mention-menu"
      role="listbox"
      aria-label="Mention"
      className="absolute bottom-full left-0 z-30 mb-1.5 w-60 overflow-hidden rounded-lg border border-ink-200 bg-white py-1 shadow-lg"
    >
      {options.map((name, i) => {
        const isAgent = name === ASSISTANT_NAME;
        const on = i === active;
        return (
          <li
            key={name}
            role="option"
            aria-selected={on}
            data-testid="mention-option"
            data-name={name}
            data-active={on || undefined}
            className={`flex h-8 cursor-pointer items-center gap-2 px-2.5 text-[0.87rem] ${on ? 'bg-accent-600 text-white' : 'text-ink-800'}`}
            onMouseDown={(e) => e.preventDefault() /* keep the input focused */}
            onMouseEnter={() => onHover(i)}
            onClick={() => onPick(name)}
          >
            {isAgent ? (
              <span className={`flex h-5 w-5 shrink-0 items-center justify-center rounded text-[0.6rem] font-semibold ${on ? 'bg-white text-accent-700' : 'bg-accent-600 text-white'}`}>
                Ch
              </span>
            ) : (
              <span
                className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[0.66rem] font-semibold text-white ${on ? 'ring-1 ring-white/70' : ''}`}
                style={{ background: personaColour(name) }}
              >
                {name.slice(0, 1)}
              </span>
            )}
            <span className="font-medium">{name}</span>
            {isAgent && <span className={`ml-auto text-[0.76rem] ${on ? 'text-accent-100' : 'text-ink-400'}`}>assistant</span>}
          </li>
        );
      })}
    </ul>
  );
}
