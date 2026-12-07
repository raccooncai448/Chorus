// The Slack-style message box of the user view: a bordered, rounded box with a
// growing textarea, the shared @-mention autocomplete, and a send button. The
// channel has one (top-level messages) and the thread pane has one (replies,
// with "Also send to # channel"). Both are locked while the chat plays a trace.
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { ASSISTANT_NAME, matchMentions, MentionMenu, mentionTokenAt } from '../components/Mentions';
import { useUser } from './store';

export const CHANNEL = 'trading-desk';
export const LOCKED_TEXT = 'Input is locked while a trace plays';
const MAX_HEIGHT = 200;

/** `thread`: the root seq this box replies to (the thread pane's box); without it, the channel's box. */
export default function UserComposer({ thread }: { thread?: number }) {
  const inThread = thread !== undefined;
  const id = inThread ? 'user-thread' : 'user';
  const send = useUser((s) => s.send);
  const locked = useUser((s) => s.trace !== null);
  const [broadcast, setBroadcast] = useState(false);
  const coworkersOn = useUser((s) => s.coworkersAvailable && s.level !== 'off');
  const coworkers = useUser((s) => s.names);
  const prefill = useUser((s) => (inThread ? null : s.prefill));
  // Chorus first, then the co-workers that are around. Never User themself.
  const names = coworkersOn ? [ASSISTANT_NAME, ...coworkers] : [ASSISTANT_NAME];

  const [text, setText] = useState('');
  const [caret, setCaret] = useState(0);
  const [dismissed, setDismissed] = useState(false);
  const [active, setActive] = useState(0);
  const input = useRef<HTMLTextAreaElement>(null);
  const nextCaret = useRef<number | null>(null);
  const token = dismissed || locked ? null : mentionTokenAt(text, caret);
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

  // Locking drops any draft: it could not be sent, and must not reappear in the next chat.
  useEffect(() => {
    if (!locked) return;
    setText('');
    setCaret(0);
    setBroadcast(false);
  }, [locked]);

  useEffect(() => {
    if (!prefill || locked) return;
    setText(prefill.text);
    setCaret(prefill.text.length);
    setDismissed(true);
    nextCaret.current = prefill.text.length;
    input.current?.focus();
  }, [prefill]);

  // Opening a thread (or switching to another) puts the cursor in its box, with a clean slate.
  useEffect(() => {
    if (!inThread) return;
    setText('');
    setCaret(0);
    setBroadcast(false);
    input.current?.focus();
  }, [thread]); // eslint-disable-line react-hooks/exhaustive-deps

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
    if (locked || !text.trim()) return;
    void send(text, inThread ? { replyTo: thread, broadcast } : undefined);
    setBroadcast(false);
    setText('');
    setCaret(0);
    input.current?.focus();
  };

  const startMention = () => {
    if (locked) return;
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
    }
  };

  const canSend = !locked && text.trim().length > 0;
  return (
    <div className={`shrink-0 ${inThread ? 'px-4 pb-4 pt-1' : 'px-5 pb-5'}`}>
      <div
        className={`relative rounded-xl border shadow-[0_1px_2px_rgba(23,23,28,0.04)] transition-colors ${
          locked ? 'cursor-not-allowed border-ink-200 bg-ink-50' : 'border-ink-300 bg-white focus-within:border-ink-500'
        }`}
        data-testid={`${id}-composer`}
        data-locked={locked || undefined}
        title={locked ? LOCKED_TEXT : undefined}
      >
        {menuOpen && (
          <div className="absolute bottom-full left-2 z-30">
            <MentionMenu options={options} active={activeIdx} onHover={setActive} onPick={accept} />
          </div>
        )}
        <textarea
          ref={input}
          rows={1}
          data-testid={`${id}-composer-input`}
          aria-label={inThread ? 'Reply in thread' : `Message #${CHANNEL}`}
          placeholder={locked ? LOCKED_TEXT : inThread ? 'Reply…' : `Message #${CHANNEL}`}
          disabled={locked}
          className="block w-full resize-none bg-transparent px-3.5 pb-1 pt-3 text-[15px] leading-[22px] text-ink-900 outline-none placeholder:text-ink-400 disabled:cursor-not-allowed"
          autoComplete="off"
          role="combobox"
          aria-expanded={menuOpen}
          aria-autocomplete="list"
          value={locked ? '' : text}
          onChange={(e) => {
            if (locked) return;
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
        {inThread && (
          <label className={`flex h-7 select-none items-center gap-2 px-3.5 text-[13px] ${locked ? 'cursor-not-allowed text-ink-400' : 'cursor-pointer text-ink-600'}`}>
            <input
              type="checkbox"
              data-testid="user-thread-broadcast"
              checked={broadcast && !locked}
              disabled={locked}
              onChange={(e) => !locked && setBroadcast(e.target.checked)}
              className="h-[14px] w-[14px] cursor-pointer rounded border-ink-300 accent-accent-600 disabled:cursor-not-allowed"
            />
            <span>
              Also send to <span className={`font-medium ${locked ? '' : 'text-ink-700'}`}># {CHANNEL}</span>
            </span>
          </label>
        )}
        <div className="flex h-10 items-center gap-1 pl-2 pr-2">
          <button
            type="button"
            data-testid={`${id}-mention-button`}
            title="Mention someone"
            aria-label="Mention someone"
            disabled={locked}
            onMouseDown={(e) => e.preventDefault()}
            onClick={startMention}
            className="flex h-7 w-7 items-center justify-center rounded-md text-[16px] font-medium leading-none text-ink-500 hover:bg-ink-100 hover:text-ink-800 disabled:cursor-not-allowed disabled:text-ink-300 disabled:hover:bg-transparent"
          >
            @
          </button>
          <span className={`ml-auto mr-2 truncate text-[12px] text-ink-400 transition-opacity ${canSend ? 'opacity-100' : 'opacity-0'}`}>
            <b className="font-semibold">Shift + Enter</b> for a new line
          </span>
          <button
            type="button"
            data-testid={`${id}-composer-send`}
            aria-label={inThread ? 'Send reply' : 'Send message'}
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
