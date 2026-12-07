// Avatar colours.

/** The four co-workers' colours. */
const PERSONA_COLOURS: Record<string, string> = {
  Alice: '#8a5a9e', // plum
  Bob: '#a17a22', // ochre
  Carol: '#3d8a6a', // green
  Dave: '#3f8496', // teal
};
/** Anyone else (e.g. the senders of a scripted trace) gets one of these by name. */
const OTHERS = [...Object.values(PERSONA_COLOURS), '#a2574f', '#5b6bb0', '#7a7f3a', '#a0527c', '#52789a', '#8a6a4a'];
/** The person using the chat: a neutral slate, distinct from the co-workers. */
const USER_COLOUR = '#4f5d75';

export function personaColour(name: string): string {
  if (PERSONA_COLOURS[name]) return PERSONA_COLOURS[name];
  if (name === 'User') return USER_COLOUR;
  let h = 0;
  for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return OTHERS[h % OTHERS.length];
}
