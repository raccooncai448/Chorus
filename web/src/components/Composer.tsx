import { useLayoutEffect, useRef, useState } from 'react';
import { PERSONAS, useStore, viewState } from '../state/store';
import { matchMentions, mentionTokenAt, MentionText } from './Mentions';
import { clip, personaColour } from './ui';

export default function Composer() {
  const persona = useStore((s) => s.persona);
  const setPersona = useStore((s) => s.setPersona);
  const setReplyTo = useStore((s) => s.setReplyTo);
  const send = useStore((s) => s.sendMessage);
  const parent = useStore((s) => (s.replyTo !== null ? viewState(s).messages[s.replyTo] : undefined));
  const [text, setText] = useState('');
  const input = useRef<HTMLInputElement>(null);
  // Mention autocomplete: the `@token` at the caret decides whether the menu is open.
  const [caret, setCaret] = useState(0);
  const [dismissed, setDismissed] = useState(false); // Escape or blur; cleared by the next edit
  const [active, setActive] = useState(0);
  const nextCaret = useRef<number | null>(null);
  const token = dismissed ? null : mentionTokenAt(text, caret);
  const options = token ? matchMentions(token.query) : [];
  const menuOpen = options.length > 0;
  const activeIdx = Math.min(active, options.length - 1);

  // After a mention is inserted, put the caret right behind it.
  useLayoutEffect(() => {
    if (nextCaret.current === null) return;
    input.current?.setSelectionRange(nextCaret.current, nextCaret.current);
    nextCaret.current = null;
  }, [text]);

  const syncCaret = () => {
    const el = input.current;
    if (el) setCaret(el.selectionStart ?? el.value.length);
  };

  const accept = (name: string) => {
    if (!token) return;
    const before = text.slice(0, token.start);
    // Swallow the rest of a half-typed word and one following space, so there is exactly one.
    const after = text.slice(caret).replace(/^\w*/, '').replace(/^ /, '');
    const head = `${before}@${name} `;
    nextCaret.current = head.length;
    setText(head + after);
    setCaret(head.length);
    setActive(0);
    input.current?.focus();
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (!menuOpen || e.nativeEvent.isComposing) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const step = e.key === 'ArrowDown' ? 1 : -1;
      setActive((activeIdx + step + options.length) % options.length);
    } else if (e.key === 'Enter' || e.key === 'Tab') {
      e.preventDefault(); // accept the mention; do not send
      accept(options[activeIdx]);
    } else if (e.key === 'Escape') {
      e.preventDefault();
      setDismissed(true);
    }
  };

  const submit = () => {
    if (!text.trim()) return;
    void send(text);
    setText('');
    input.current?.focus();
  };

  const insertAgent = () => {
    if (!/@agent/i.test(text)) {
      const next = text ? `@agent ${text}` : '@agent ';
      setText(next);
      setCaret(next.length);
      setDismissed(true);
    }
    input.current?.focus();
  };

  return (
    <div className="shrink-0 border-t border-ink-200 bg-white">
      {parent && (
        <div className="flex h-8 items-center gap-2 border-b border-ink-100 bg-ink-50 px-4 text-[0.8rem] text-ink-600" data-testid="reply-chip">
          <span className="text-ink-400">Replying to</span>
          <span className="font-medium" style={{ color: parent.is_agent ? undefined : personaColour(parent.sender) }}>
            {parent.is_agent ? 'Agent' : parent.sender}
          </span>
          <span className="min-w-0 flex-1 truncate"><MentionText text={clip(parent.text, 80)} /></span>
          <button type="button" className="rounded px-1.5 text-ink-500 hover:bg-ink-200" onClick={() => setReplyTo(null)} aria-label="Cancel reply">
            ✕
          </button>
        </div>
      )}
      <form
        className="flex h-[3.25rem] items-center gap-2 px-4"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <div className="relative shrink-0">
          <span className="pointer-events-none absolute left-2.5 top-1/2 h-2.5 w-2.5 -translate-y-1/2 rounded-full" style={{ background: personaColour(persona) }} />
          <select
            data-testid="persona-select"
            aria-label="Send as"
            className="ctl w-[6.4rem] pl-7 pr-1 font-medium"
            value={persona}
            onChange={(e) => setPersona(e.target.value)}
          >
            {PERSONAS.map((p) => (
              <option key={p}>{p}</option>
            ))}
          </select>
        </div>
        <button type="button" data-testid="insert-agent" className="btn shrink-0 px-2 font-mono text-[0.8rem] text-accent-700" onClick={insertAgent} title="Mention the agent">
          @agent
        </button>
        <div className="relative min-w-0 flex-1">
          {menuOpen && (
            <ul
              data-testid="mention-menu"
              role="listbox"
              aria-label="Mention"
              className="absolute bottom-full left-0 z-30 mb-1.5 w-60 overflow-hidden rounded-lg border border-ink-200 bg-white py-1 shadow-lg"
            >
              {options.map((name, i) => {
                const isAgent = name === 'agent';
                const on = i === activeIdx;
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
                    onMouseEnter={() => setActive(i)}
                    onClick={() => accept(name)}
                  >
                    {isAgent ? (
                      <span className={`flex h-5 w-5 shrink-0 items-center justify-center rounded text-[0.6rem] font-semibold ${on ? 'bg-white text-accent-700' : 'bg-accent-600 text-white'}`}>
                        Ag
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
          )}
          <input
            ref={input}
            data-testid="composer-input"
            className="ctl w-full"
            placeholder={`Message as ${persona}`}
            autoComplete="off"
            role="combobox"
            aria-expanded={menuOpen}
            aria-autocomplete="list"
            value={text}
            onChange={(e) => {
              setText(e.target.value);
              setCaret(e.target.selectionStart ?? e.target.value.length);
              setDismissed(false);
              setActive(0);
            }}
            onKeyDown={onKeyDown}
            onKeyUp={syncCaret}
            onClick={syncCaret}
            onSelect={syncCaret}
            onBlur={() => setDismissed(true)}
          />
        </div>
        <button type="submit" data-testid="composer-send" className="btn btn-primary shrink-0" disabled={!text.trim()}>
          Send
        </button>
      </form>
    </div>
  );
}
