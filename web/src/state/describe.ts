// One readable line per event, used by the stage strip caption and the Events tab.
import type { ChorusEvent } from './types.gen';

export type Stage = 'log' | 'router' | 'agents' | 'sequencer';
export const STAGES: { id: Stage; name: string }[] = [
  { id: 'log', name: 'Log' },
  { id: 'router', name: 'Router' },
  { id: 'agents', name: 'Agents' },
  { id: 'sequencer', name: 'Sequencer' },
];

export interface Described {
  stage: Stage | null;
  caption: string;
  /** Major events own the caption; minor ones only show when nothing major is up. */
  major: boolean;
  tone: 'normal' | 'bad';
  /** The request the event is about, for selection and highlighting. */
  requestId: string | null;
  /** Classification method, shown as a tag in the Events tab. */
  method?: string;
}

export function stageOf(actor: string): Stage | null {
  if (actor === 'ingest') return 'log';
  if (actor === 'router') return 'router';
  if (actor === 'sequencer') return 'sequencer';
  if (actor === 'supervisor' || actor.startsWith('agent')) return 'agents';
  return null;
}

const clip = (s: string, n: number) => (s.length > n ? s.slice(0, n - 1).trimEnd() + '…' : s);

export function describe(ev: ChorusEvent, label: (rid: string) => string): Described {
  const base = { stage: stageOf(ev.actor), major: false, tone: 'normal' as const, requestId: null as string | null };
  switch (ev.type) {
    case 'run_started': {
      const p = ev.payload;
      return { ...base, caption: `Run started${p.scenario ? `: ${p.scenario}` : ''} (${p.mode})` };
    }
    case 'run_finished':
      return {
        ...base,
        major: true,
        caption: ev.payload.reason === 'quiescent' ? 'Run finished: every request is settled' : 'Run stopped at the time cap',
        tone: ev.payload.reason === 'quiescent' ? 'normal' : 'bad',
      };
    case 'message_logged': {
      const m = ev.payload.message;
      return { ...base, major: true, caption: `Message ${m.seq} from ${m.sender}: “${clip(m.text, 56)}”` };
    }
    case 'message_classified': {
      const p = ev.payload;
      const rid = p.target;
      const lat = p.latency_ms >= 1 ? ` in ${Math.round(p.latency_ms)} ms` : '';
      if (p.kind === 'CHATTER') return { ...base, major: true, caption: 'Chatter, ignored', method: p.method };
      const what =
        p.kind === 'NEW'
          ? 'a new request'
          : p.kind === 'AMEND'
            ? `an amendment${rid ? ` to ${label(rid)}` : ''}`
            : p.kind === 'FOLLOW_UP'
              ? `a follow-up${rid ? ` to ${label(rid)}` : ''}`
              : `a cancel${rid ? ` of ${label(rid)}` : ''}`;
      return { ...base, requestId: rid, caption: `Message ${p.seq} classified as ${what}${lat}`, method: p.method };
    }
    case 'request_created': {
      const r = ev.payload.request;
      const dep = r.depends_on ? `, a follow-up to ${label(r.depends_on)}` : '';
      const unsure = r.low_confidence ? ' (router unsure: default reading)' : '';
      return { ...base, major: true, requestId: r.id, caption: `New request ${r.label}${dep}${unsure}` };
    }
    case 'request_amended': {
      const { request: r, cause } = ev.payload;
      return {
        ...base,
        major: true,
        requestId: r.id,
        caption:
          cause === 'dependency'
            ? `Re-opens ${r.label} at version ${r.version}: an earlier request changed`
            : `Amends ${r.label} to version ${r.version}`,
      };
    }
    case 'request_started': {
      const { request: r, agent_id } = ev.payload;
      return { ...base, requestId: r.id, caption: `${agent_id} started ${r.label}` };
    }
    case 'request_restarted': {
      const { request: r } = ev.payload;
      return { ...base, major: true, requestId: r.id, caption: `${r.label} goes back in the queue after a crash (restart ${r.restarts})` };
    }
    case 'request_cancelled': {
      const { request: r, by } = ev.payload;
      return { ...base, major: true, requestId: r.id, caption: `${by} cancelled ${r.label}` };
    }
    case 'request_failed': {
      const { request: r, reason } = ev.payload;
      return { ...base, major: true, tone: 'bad', requestId: r.id, caption: `${r.label} failed: ${reason}` };
    }
    case 'agent_spawned': {
      const { agent: a, seeded } = ev.payload;
      return {
        ...base,
        requestId: a.thread_id,
        caption: `Spawned ${a.id} for ${label(a.thread_id)}'s thread${seeded ? ', seeded from the board' : ''}`,
        major: seeded,
      };
    }
    case 'agent_woken': {
      const p = ev.payload;
      return { ...base, stage: 'agents', requestId: p.request_id, caption: `Woke ${p.agent_id} for ${label(p.request_id)}` };
    }
    case 'agent_phase': {
      const a = ev.payload.agent;
      const on = a.current_request ? ` on ${label(a.current_request)}` : '';
      const text: Record<string, string> = {
        queued: `${a.id} is waiting for a work slot`,
        thinking: `${a.id} is thinking${on}`,
        tool: `${a.id} is running ${a.current_tool ?? 'a tool'}${on}`,
        submitting: `${a.id} is submitting${on}`,
        idle: `${a.id} is idle`,
        retired: `${a.id} retired`,
        crashed: `${a.id} crashed`,
      };
      return { ...base, requestId: a.current_request, caption: text[a.phase] ?? `${a.id}: ${a.phase}` };
    }
    case 'agent_folded': {
      const p = ev.payload;
      const first = p.from_version === 0;
      return {
        ...base,
        major: !first,
        requestId: p.request_id,
        caption: first
          ? `${p.agent.id} read ${label(p.request_id)} at version ${p.to_version}`
          : `${p.agent.id} folded the update into ${label(p.request_id)} (version ${p.from_version} to ${p.to_version})`,
      };
    }
    case 'agent_retired': {
      const { agent: a, reason } = ev.payload;
      return { ...base, caption: `${a.id} retired (${reason === 'idle' ? 'idle past keep-alive' : 'context limit'})` };
    }
    case 'agent_crashed': {
      const { agent: a, error } = ev.payload;
      return { ...base, major: true, tone: 'bad', caption: `${a.id} crashed: ${clip(error, 60)}` };
    }
    case 'tool_started': {
      const p = ev.payload;
      const args = Object.entries(p.args)
        .map(([k, v]) => `${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`)
        .join(', ');
      return { ...base, requestId: p.request_id, caption: `${p.agent_id} calls ${p.tool}(${clip(args, 40)}) for ${label(p.request_id)}` };
    }
    case 'tool_finished': {
      const p = ev.payload;
      return {
        ...base,
        requestId: p.request_id,
        tone: p.ok ? 'normal' : 'bad',
        caption: `${p.tool} ${p.ok ? 'returned' : 'failed'} after ${fmtMs(p.ms)} (${p.agent_id}, ${label(p.request_id)})`,
      };
    }
    case 'answer_drafted': {
      const p = ev.payload;
      return { ...base, requestId: p.request_id, caption: `${p.agent_id} drafted ${label(p.request_id)} at stamp ${p.stamp}` };
    }
    case 'answer_submitted': {
      const p = ev.payload;
      return {
        ...base,
        major: true,
        requestId: p.request_id,
        caption: `${p.agent_id} submits ${label(p.request_id)} at stamp ${p.stamp}; gate waits for the router to reach message ${p.barrier}`,
      };
    }
    case 'gate_verdict': {
      const p = ev.payload;
      const l = label(p.request_id);
      switch (p.verdict) {
        case 'ok':
          return { ...base, requestId: p.request_id, caption: `Gate passed ${l}: stamp ${p.stamp} is current` };
        case 'stale':
          return {
            ...base,
            major: true,
            tone: 'bad',
            requestId: p.request_id,
            caption: `Refused a stale answer to ${l}: stamp ${p.stamp}, version ${p.version}`,
          };
        case 'duplicate':
          return { ...base, major: true, requestId: p.request_id, caption: `Dropped a duplicate answer to ${l} at stamp ${p.stamp}` };
        case 'dep_unsettled':
          return {
            ...base,
            major: true,
            requestId: p.request_id,
            caption: `Held ${l}: ${p.dep ? label(p.dep) : 'an earlier request'} must settle first`,
          };
        default:
          return { ...base, major: true, requestId: p.request_id, caption: `Dropped an answer to ${l}: the request has ended` };
      }
    }
    case 'reply_posted': {
      const { request: r, kind, message: m } = ev.payload;
      const text: Record<string, string> = {
        answer: `Posted answer to ${r.label} at stamp ${m.version}`,
        correction: `Posted correction to ${r.label} at stamp ${m.version}`,
        cancel_ack: `Acknowledged the cancel of ${r.label}`,
        failure: `Posted a failure notice for ${r.label}`,
      };
      return { ...base, major: true, tone: kind === 'failure' ? 'bad' : 'normal', requestId: r.id, caption: text[kind] };
    }
  }
}

export function fmtMs(ms: number): string {
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`;
}

export function fmtT(seconds: number, digits = 1): string {
  return `${seconds.toFixed(digits)} s`;
}
