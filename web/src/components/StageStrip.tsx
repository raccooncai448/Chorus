import { Fragment, useEffect, useReducer } from 'react';
import { STAGES } from '../state/describe';
import { captionMs, useStore, viewState } from '../state/store';

/**
 * Log -> Router -> Agents -> Sequencer, with a one-line caption for the event
 * that just happened. A stale verdict turns the strip into a red banner that
 * stays until that request's next reply (SPEC 9.4).
 */
export default function StageStrip() {
  const focus = useStore((s) => s.focus);
  const st = useStore(viewState);
  const speed = useStore((s) => (s.tab === 'replay' ? s.replay.speed : 1));
  const replayPaused = useStore((s) => s.tab === 'replay' && !s.replay.playing && s.replay.index < s.replay.events.length);
  const play = useStore((s) => s.play);
  const select = useStore((s) => s.select);
  const [, bump] = useReducer((x: number) => x + 1, 0);

  // Captions expire after 1.5 s / speed unless pinned (step mode).
  useEffect(() => {
    if (!focus || focus.pinned) return;
    const left = focus.at + captionMs(speed) - performance.now();
    if (left <= 0) return;
    const id = setTimeout(bump, left + 10);
    return () => clearTimeout(id);
  }, [focus, speed]);

  const live = focus && (focus.pinned || performance.now() - focus.at <= captionMs(speed)) ? focus : null;
  const stale = st.stale.length ? st.stale[st.stale.length - 1] : null;
  const staleLabel = stale ? (st.requests[stale.request_id]?.label ?? stale.request_id) : '';
  const empty = st.count === 0;

  return (
    <div
      data-testid="stage-strip"
      className={`flex h-[3.25rem] shrink-0 items-center gap-4 border-b px-4 transition-colors ${
        stale ? 'border-red-200 bg-red-50' : 'border-ink-200 bg-white'
      }`}
    >
      <ol className={`flex shrink-0 items-center ${stale ? 'gap-1' : 'gap-1.5'}`}>
        {STAGES.map((stage, i) => {
          const on = !empty && live?.stage === stage.id;
          const bad = on && (live?.tone === 'bad' || (stale !== null && stage.id === 'sequencer'));
          return (
            <Fragment key={stage.id}>
              {i > 0 && (
                <li aria-hidden className={`text-[0.8rem] ${stale ? 'text-red-300' : 'text-ink-300'}`}>
                  →
                </li>
              )}
              <li
                data-testid={`stage-${stage.id}`}
                data-active={on || undefined}
                className={`flex h-7 items-center rounded-md px-2.5 text-[0.87rem] font-medium transition-colors duration-150 ${
                  bad
                    ? 'bg-red-600 text-white'
                    : on
                      ? 'bg-accent-600 text-white'
                      : empty
                        ? 'bg-ink-50 text-ink-300'
                        : stale
                          ? 'bg-white/70 text-ink-600 ring-1 ring-inset ring-red-100'
                          : 'bg-ink-100 text-ink-600'
                }`}
              >
                {stage.name}
              </li>
            </Fragment>
          );
        })}
      </ol>

      {stale ? (
        <div
          key={stale.eid}
          role="alert"
          data-testid="stale-banner"
          onClick={() => select(stale.request_id)}
          className="banner-in flex h-8 min-w-0 flex-1 cursor-pointer items-center gap-2.5 rounded-md bg-red-600 pl-3 pr-1.5 text-white shadow-sm"
        >
          <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden className="shrink-0">
            <path d="M2.5 2.5l9 9M11.5 2.5l-9 9" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" />
          </svg>
          <span className="whitespace-nowrap text-[0.93rem] font-semibold">
            Refused a stale answer to {staleLabel}: stamp {stale.stamp}, version {stale.version}
          </span>
          {replayPaused && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                play();
              }}
              data-testid="banner-resume"
              title="Playback paused on the refusal"
              className="ml-auto h-6 shrink-0 rounded bg-white/15 px-2 text-[0.76rem] font-medium hover:bg-white/25"
            >
              Resume
            </button>
          )}
        </div>
      ) : (
        <div className="flex min-w-0 flex-1 items-center border-l border-ink-200 pl-4" data-testid="stage-caption">
          {empty ? (
            <span className="text-[0.87rem] text-ink-300">Each event lights up its stage here</span>
          ) : live ? (
            <span key={live.eid} className={`caption-in truncate text-[0.93rem] font-medium ${live.tone === 'bad' ? 'text-red-700' : 'text-ink-800'}`}>
              {live.caption}
            </span>
          ) : null}
        </div>
      )}
    </div>
  );
}
