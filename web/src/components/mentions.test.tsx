// Render tests for mentions: the shared tokenizer and chip.
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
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
