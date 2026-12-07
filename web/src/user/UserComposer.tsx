// The Slack-style message box of the user view: a bordered, rounded box with a
// growing textarea, the shared @-mention autocomplete, and a send button.
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ASSISTANT_NAME, matchMentions, MentionMenu, mentionTokenAt, MentionText } from '../components/Mentions';
import { clip } from '../components/ui';
import { displayName } from './bits';
import { useUser } from './store';

export const CHANNEL = 'trading-desk';
const MAX_HEIGHT = 200;

export default function UserComposer() {
  const send = useUser((s) => s.send);
  const setReplyTo = useUser((s) => s.setReplyTo);
  const parent = useUser((s) => (s.replyTo !== null ? s.state.messages[s.replyTo] : undefined));
  const coworkersOn = useUser((s) => s.coworkersAvailable && s.level !== 'off');
  const coworkers = useUser((s) => s.names);
  const prefill = useUser((s) => s.prefill);
  // Chorus first, then the co-workers that are around. Never User themself.
  const names = coworkersOn ? [ASSISTANT_NAME, ...coworkers] : [ASSISTANT_NAME];

  const [text, setText] = useState('');
  const [caret, setCaret] = useState(0);
  const [dismissed, setDismissed] = useState(false);
  const [active, setActive] = useState(0);
  const input = useRef<HTMLTextAreaElement>(null);
  const nextCaret = useRef<number | null>(null);
  const token = dismissed ? null : mentionTokenAt(text, caret);
  const options = token ? matchMentions(token.query, names) : [];
  const menuOpen = options.length > 0;
  const activeIdx = Math.min(active, options.length - 1);

  useLayoutEffect(() => {
    const el = input.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT)}px`;
    if (nextCaret.current !== null) {
      el.setSelectionRange(nextCaret.current, nextCaret.current);
      nextCaret.current = null;
    }
  }, [text]);

  useEffect(() => {
    if (!prefill) return;
    setText(prefill.text);
    setCaret(prefill.text.length);
    setDismissed(true);
    nextCaret.current = prefill.text.length;
    input.current?.focus();
  }, [prefill]);

  // Picking "Reply in thread" puts the cursor in the box.
  useEffect(() => {
    if (parent) input.current?.focus();
  }, [parent?.seq]); // eslint-disable-line react-hooks/exhaustive-deps

  const syncCaret = () => {
    const el = input.current;
    if (el) setCaret(el.selectionStart ?? el.value.length);
  };

  const accept = (name: string) => {
    if (!token) return;
    const before = text.slice(0, token.start);
    const after = text.slice(caret).replace(/^\w*/, '').replace(/^ /, '');
    const head = `${before}@${name} `;
    nextCaret.current = head.length;
    setText(head + after);
    setCaret(head.length);
    setActive(0);
    input.current?.focus();
  };

  const submit = () => {
    if (!text.trim()) return;
    void send(text);
    setText('');
    setCaret(0);
    input.current?.focus();
  };

  const startMention = () => {
    const el = input.current;
    const at = el?.selectionStart ?? text.length;
    const needsSpace = at > 0 && !/\s/.test(text[at - 1]);
    const head = `${text.slice(0, at)}${needsSpace ? ' ' : ''}@`;
    nextCaret.current = head.length;
    setText(head + text.slice(at));
    setCaret(head.length);
    setDismissed(false);
    setActive(0);
    el?.focus();
  };

  const onKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing) return;
    if (menuOpen) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        setActive((activeIdx + (e.key === 'ArrowDown' ? 1 : -1) + options.length) % options.length);
        return;
      }
      if (e.key === 'Enter' || e.key === 'Tab') {
        e.preventDefault(); // accept the mention; do not send
        accept(options[activeIdx]);
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        setDismissed(true);
        return;
      }
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      submit();
    } else if (e.key === 'Escape' && parent) {
      setReplyTo(null);
    }
  };

  const canSend = text.trim().length > 0;
  return (
    <div className="shrink-0 px-5 pb-5">
      <div
        className="relative rounded-xl border border-ink-300 bg-white shadow-[0_1px_2px_rgba(23,23,28,0.04)] transition-colors focus-within:border-ink-500"
        data-testid="user-composer"
      >
        {menuOpen && (
          <div className="absolute bottom-full left-2 z-30">
            <MentionMenu options={options} active={activeIdx} onHover={setActive} onPick={accept} />
          </div>
        )}
        {parent && (
          <div className="flex h-9 items-center gap-1.5 rounded-t-xl border-b border-ink-200 bg-ink-50 pl-3.5 pr-1.5 text-[13px] text-ink-600" data-testid="user-reply-chip">
            <span className="shrink-0 text-ink-500">Replying to</span>
            <span className="shrink-0 font-semibold text-ink-800">{displayName(parent.sender, parent.is_agent)}</span>
            <span className="min-w-0 flex-1 truncate text-ink-500">
              <MentionText text={clip(parent.text.split('\n')[0], 110)} />
            </span>
            <button
              type="button"
              data-testid="user-reply-cancel"
              aria-label="Cancel reply"
              onClick={() => setReplyTo(null)}
              className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-ink-500 hover:bg-ink-200 hover:text-ink-800"
            >
              <svg width="10" height="10" viewBox="0 0 10 10" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden>
                <path d="M1.5 1.5l7 7M8.5 1.5l-7 7" />
              </svg>
            </button>
          </div>
        )}
        <textarea
          ref={input}
          rows={1}
          data-testid="user-composer-input"
          aria-label={`Message #${CHANNEL}`}
          placeholder={`Message #${CHANNEL}`}
          className="block w-full resize-none bg-transparent px-3.5 pb-1 pt-3 text-[15px] leading-[22px] text-ink-900 outline-none placeholder:text-ink-400"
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
        <div className="flex h-10 items-center gap-1 pl-2 pr-2">
          <button
            type="button"
            data-testid="user-mention-button"
            title="Mention someone"
            aria-label="Mention someone"
            onMouseDown={(e) => e.preventDefault()}
            onClick={startMention}
            className="flex h-7 w-7 items-center justify-center rounded-md text-[16px] font-medium leading-none text-ink-500 hover:bg-ink-100 hover:text-ink-800"
          >
            @
          </button>
          <span className={`ml-auto mr-2 text-[12px] text-ink-400 transition-opacity ${canSend ? 'opacity-100' : 'opacity-0'}`}>
            <b className="font-semibold">Shift + Enter</b> for a new line
          </span>
          <button
            type="button"
            data-testid="user-composer-send"
            aria-label="Send message"
            title="Send"
            disabled={!canSend}
            onClick={submit}
            className={`flex h-7 w-9 items-center justify-center rounded-md transition-colors ${
              canSend ? 'bg-accent-600 text-white hover:bg-accent-700' : 'text-ink-300'
            }`}
          >
            <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden>
              <path d="M1.7 1.6a.6.6 0 0 1 .8-.6l12 6.400a.6.6 0 0 1 0 1.100l-12 6.5a.6.6 0 0 1-.8-.7L3.300 8.700 9 8 3.300 7.300 1.700 1.600Z" />
            </svg>
          </button>
        </div>
      </div>
    </div>
  );
}
