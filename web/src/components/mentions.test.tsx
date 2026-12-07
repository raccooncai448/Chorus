// Render tests for mentions: the shared tokenizer/chip and the composer's autocomplete.
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useStore } from '../state/store';
import Composer from './Composer';
import { MentionText, mentionTokenAt, tokenizeMentions } from './Mentions';

describe('mention tokenizer', () => {
  const chips = (text: string) => {
    const { container } = render(<MentionText text={text} />);
    return { container, chips: screen.queryAllByTestId('mention') };
  };

  it('renders known mentions as chips and keeps the text intact', () => {
    const text = '@Chorus ask @Alice, then (@BOB) and @carol; @agent and @CHORUS: both the assistant.';
    const { container, chips: found } = chips(text);
    expect(found.map((c) => c.textContent)).toEqual(['@Chorus', '@Alice', '@BOB', '@carol', '@agent', '@CHORUS']);
    expect(found.map((c) => c.getAttribute('data-name'))).toEqual(['Chorus', 'Alice', 'Bob', 'Carol', 'Chorus', 'Chorus']);
    expect(found[0].className).toContain('mention');
    expect(container.textContent).toBe(text);
  });

  it('leaves emails, unknown names and longer words alone', () => {
    const text = 'mail a@agent.com or bob@Alice.org, c@chorus.io, ping @zed, @agents, @@agent, @choruses, @@Chorus and @ alone';
    const { container, chips: found } = chips(text);
    expect(found).toHaveLength(0);
    expect(container.textContent).toBe(text);
  });

  it('splits into text and mention parts', () => {
    expect(tokenizeMentions('hi @Dave!')).toEqual([
      { kind: 'text', text: 'hi ' },
      { kind: 'mention', text: '@Dave', name: 'Dave' },
      { kind: 'text', text: '!' },
    ]);
    expect(tokenizeMentions('')).toEqual([]);
  });

  it('finds the token at the caret only at the start or after whitespace', () => {
    expect(mentionTokenAt('@', 1)).toEqual({ start: 0, query: '' });
    expect(mentionTokenAt('hey @al there', 7)).toEqual({ start: 4, query: 'al' });
    expect(mentionTokenAt('a@al', 4)).toBeNull();
    expect(mentionTokenAt('@al ', 4)).toBeNull();
  });
});

describe('composer mention autocomplete', () => {
  const send = vi.fn(async () => {});
  const original = useStore.getState().sendMessage;
  beforeEach(() => {
    send.mockClear();
    act(() => useStore.setState({ sendMessage: send, replyTo: null }));
  });
  afterEach(() => act(() => useStore.setState({ sendMessage: original })));

  const setup = () => {
    render(<Composer />);
    return screen.getByTestId('composer-input') as HTMLInputElement;
  };
  /** Set the value with the caret at `caret` (default: the end), as typing would. */
  const type = (input: HTMLInputElement, value: string, caret = value.length) =>
    fireEvent.change(input, { target: { value, selectionStart: caret, selectionEnd: caret } });
  const names = () => screen.queryAllByTestId('mention-option').map((o) => o.getAttribute('data-name'));

  it('opens on @ with Chorus first, then the personas', () => {
    const input = setup();
    expect(screen.queryByTestId('mention-menu')).toBeNull();
    type(input, '@');
    expect(screen.getByTestId('mention-menu')).toBeTruthy();
    expect(names()).toEqual(['Chorus', 'Alice', 'Bob', 'Carol', 'Dave', 'User']);
    const first = screen.getAllByTestId('mention-option')[0];
    expect(first.getAttribute('aria-selected')).toBe('true');
    expect(first.textContent).toContain('assistant');
  });

  it('Enter inserts "@Chorus " and does not send', () => {
    const input = setup();
    type(input, '@');
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(input.value).toBe('@Chorus ');
    expect(send).not.toHaveBeenCalled();
    expect(screen.queryByTestId('mention-menu')).toBeNull();
    // with the menu closed, Enter (form submit) sends as before
    fireEvent.submit(input.closest('form')!);
    expect(send).toHaveBeenCalledWith('@Chorus ');
  });

  it('filters by case-insensitive prefix; "@al" + Enter inserts "@Alice "', () => {
    const input = setup();
    type(input, '@a');
    expect(names()).toEqual(['Alice']); // the legacy @agent still works when typed, but is not offered
    type(input, '@c');
    expect(names()).toEqual(['Chorus', 'Carol']);
    type(input, '@AL');
    expect(names()).toEqual(['Alice']);
    type(input, '@al');
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(input.value).toBe('@Alice ');
    expect(send).not.toHaveBeenCalled();
  });

  it('Escape closes and leaves the text; the next edit reopens', () => {
    const input = setup();
    type(input, '@b');
    fireEvent.keyDown(input, { key: 'Escape' });
    expect(screen.queryByTestId('mention-menu')).toBeNull();
    expect(input.value).toBe('@b');
    type(input, '@bo');
    expect(names()).toEqual(['Bob']);
  });

  it('arrows move the highlight (wrapping), Tab accepts, a click accepts', () => {
    const input = setup();
    type(input, '@');
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    fireEvent.keyDown(input, { key: 'ArrowDown' });
    fireEvent.keyDown(input, { key: 'ArrowUp' });
    fireEvent.keyDown(input, { key: 'Tab' });
    expect(input.value).toBe('@Alice ');
    type(input, '@Alice @');
    fireEvent.keyDown(input, { key: 'ArrowUp' }); // wraps to the last (User)
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(input.value).toBe('@Alice @User ');
    type(input, '@Alice @Dave @');
    fireEvent.click(screen.getAllByTestId('mention-option').find((o) => o.getAttribute('data-name') === 'Carol')!);
    expect(input.value).toBe('@Alice @Dave @Carol ');
    expect(send).not.toHaveBeenCalled();
  });

  it('replaces only the token at the caret when mid-text', () => {
    const input = setup();
    type(input, 'hey @da can you check', 7);
    expect(names()).toEqual(['Dave']);
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(input.value).toBe('hey @Dave can you check');
    expect(input.selectionStart).toBe('hey @Dave '.length);
  });

  it('closes when the token stops matching and never opens inside a word', () => {
    const input = setup();
    type(input, '@zed');
    expect(screen.queryByTestId('mention-menu')).toBeNull();
    type(input, '@a ');
    expect(screen.queryByTestId('mention-menu')).toBeNull();
    type(input, 'mail a@a');
    expect(screen.queryByTestId('mention-menu')).toBeNull();
    // caret moved away from the token
    type(input, '@a hello');
    expect(screen.queryByTestId('mention-menu')).toBeNull();
  });

  it('keeps the @Chorus insert button working', () => {
    const input = setup();
    expect(screen.getByTestId('insert-agent').textContent).toBe('@Chorus');
    type(input, 'hello');
    fireEvent.click(screen.getByTestId('insert-agent'));
    expect(input.value).toBe('@Chorus hello');
    expect(screen.queryByTestId('mention-menu')).toBeNull();
    // already addressed, by either name: nothing is added
    fireEvent.click(screen.getByTestId('insert-agent'));
    expect(input.value).toBe('@Chorus hello');
    type(input, 'hey @agent hello');
    fireEvent.click(screen.getByTestId('insert-agent'));
    expect(input.value).toBe('hey @agent hello');
  });
});
