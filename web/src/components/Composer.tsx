import { useRef, useState } from 'react';
import { PERSONAS, useStore, viewState } from '../state/store';
import { clip, personaColour } from './ui';

export default function Composer() {
  const persona = useStore((s) => s.persona);
  const setPersona = useStore((s) => s.setPersona);
  const setReplyTo = useStore((s) => s.setReplyTo);
  const send = useStore((s) => s.sendMessage);
  const parent = useStore((s) => (s.replyTo !== null ? viewState(s).messages[s.replyTo] : undefined));
  const [text, setText] = useState('');
  const input = useRef<HTMLInputElement>(null);

  const submit = () => {
    if (!text.trim()) return;
    void send(text);
    setText('');
    input.current?.focus();
  };

  const insertAgent = () => {
    if (!/@agent/i.test(text)) setText((t) => (t ? `@agent ${t}` : '@agent '));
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
          <span className="min-w-0 flex-1 truncate">{clip(parent.text, 80)}</span>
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
        <input
          ref={input}
          data-testid="composer-input"
          className="ctl min-w-0 flex-1"
          placeholder={`Message as ${persona}`}
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
        <button type="submit" data-testid="composer-send" className="btn btn-primary shrink-0" disabled={!text.trim()}>
          Send
        </button>
      </form>
    </div>
  );
}
