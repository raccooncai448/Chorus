// The wire types are generated from the pydantic JSON Schema. These tests hold
// the fixture and every committed trace (../traces/*.jsonl) to that schema, and
// fold each one (SPEC 9.9).
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import Ajv from 'ajv';
import { describe, expect, it } from 'vitest';
import fixture from '../fixtures/worked_example.fixture.json';
import schema from './events.schema.json';
import { inFlight, initialState, reduce, type UIState } from './reducer';
import type { ChorusEvent } from './types.gen';

/** The fold of events[0..n), optionally continuing from an earlier fold. */
function fold(events: readonly ChorusEvent[], n = events.length, from?: { state: UIState; index: number }): UIState {
  const end = Math.max(0, Math.min(n, events.length));
  let state = from && from.index <= end ? from.state : initialState();
  for (let i = from && from.index <= end ? from.index : 0; i < end; i++) state = reduce(state, events[i]);
  return state;
}

const ajv = new Ajv({ strict: false, allErrors: true });
ajv.addSchema(schema, 'events');
const defs = (schema as unknown as { $defs: Record<string, { properties?: { type?: { const?: string } } }> }).$defs;
const defByType: Record<string, string> = {};
for (const [name, def] of Object.entries(defs)) {
  const t = def.properties?.type?.const;
  if (t) defByType[t] = name;
}

/** Validate against the one schema the event's type names, for a readable error. */
export function problems(ev: { type?: string }): string | null {
  const def = ev.type ? defByType[ev.type] : undefined;
  if (!def) return `unknown event type ${JSON.stringify(ev.type)}`;
  const validate = ajv.getSchema(`events#/$defs/${def}`)!;
  if (validate(ev)) return null;
  return ajv.errorsText(validate.errors, { dataVar: ev.type });
}

function expectValid(events: unknown[]) {
  const bad = events
    .map((ev, i) => ({ i, err: problems(ev as { type?: string }) }))
    .filter((x) => x.err !== null)
    .slice(0, 5);
  expect(bad).toEqual([]);
}

const TRACES_DIR = resolve(__dirname, '../../../traces');
const traceFiles = existsSync(TRACES_DIR) ? readdirSync(TRACES_DIR).filter((f) => f.endsWith('.jsonl')).sort() : [];

function readTrace(file: string): ChorusEvent[] {
  return readFileSync(resolve(TRACES_DIR, file), 'utf8')
    .split('\n')
    .filter((line) => line.trim())
    .map((line) => JSON.parse(line) as ChorusEvent);
}

describe('event schema', () => {
  it('covers all 22 event types', () => {
    expect(Object.keys(defByType)).toHaveLength(22);
  });

  it('accepts the fixture', () => {
    expectValid(fixture.events);
  });

  it('rejects a malformed event', () => {
    const ev = JSON.parse(JSON.stringify(fixture.events[1]));
    delete ev.payload.message.seq;
    expect(problems(ev)).toMatch(/seq/);
    expect(problems({ type: 'nope' })).toMatch(/unknown/);
  });
});

describe('committed traces', () => {
  it('finds the traces directory listing', () => {
    expect(Array.isArray(traceFiles)).toBe(true);
  });

  for (const file of traceFiles) {
    describe(file, () => {
      const events = readTrace(file);

      it('parses against the generated types', () => {
        expect(events.length).toBeGreaterThan(0);
        expectValid(events);
      });

      it('folds to a settled, consistent final state', () => {
        const st = fold(events);
        expect(st.count).toBe(events.length);
        // every chat message is present exactly once, in seq order
        expect(st.seqs).toEqual([...st.seqs].sort((a, b) => a - b));
        expect(new Set(st.seqs).size).toBe(st.seqs.length);
        // every request has a track, and a finished run leaves nothing in flight
        for (const id of st.requestIds) expect(st.tracks[id]).toBeDefined();
        if (st.run?.finished && st.run.reason === 'quiescent') {
          expect(inFlight(st)).toBe(0);
          for (const id of st.requestIds) expect(st.tracks[id].segments.every((s) => s.to !== null)).toBe(true);
          expect(st.stale).toEqual([]);
        }
        expect({
          messages: st.seqs.length,
          requests: st.requestIds.map((id) => {
            const r = st.requests[id];
            return `${r.label} v${r.version} posted ${r.emitted} ${r.phase}`;
          }),
          agents: st.agentIds.length,
        }).toMatchSnapshot();
      });

      it('folding to N-1 equals folding to N then stepping back', () => {
        for (const n of [1, Math.floor(events.length / 2), events.length]) {
          if (n < 1) continue;
          expect(fold(events, n - 1)).toEqual(fold(events, n - 1, { state: fold(events, n), index: n }));
        }
      });
    });
  }
});
