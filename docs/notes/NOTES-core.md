# NOTES-core: choices made where the spec was open (engine core, simulator, checker)

Each line is a decision plus its reason, for folding into WRITEUP.md.

## Engine
- **Deadline exemption also covers a thread that is waiting for a work slot again.** Spec 5.5 exempts requests that never started. A request that started, then lost its agent (crash, retire) or was amended after its answer, can be queued for a slot again behind a backlog; failing it for waiting would be a quiet failure of a merely queued request. The watchdog therefore only times requests whose thread currently holds a work slot (`slots.holds(thread_id)`).
- **The watchdog fails the request but does not cancel the running tool call.** It wakes the agent, which sees the terminal status at its next step boundary (as the spec's `fail` does). In the `deadline` scenario the failure reply is posted at t=5 and the run reaches quiescence when the 20 s step returns.
- **`in_flight_dependents` is transitive only through in-flight dependents.** An answered dependent is left alone (spec decision), so nothing hanging off it has changed either.
- **Validation runs against the candidate list as it is after the classifier returns**, not the list passed to the classifier. A request can fail or be cancelled while the model is thinking; an AMEND or CANCEL of it must not be applied. Order of checks is unchanged.
- **`work_on` returns at once if the request ended or settled while the agent waited for a slot**, before emitting `request_started`. Otherwise a cancelled request would be shown as "working".
- **`agent_folded` is emitted only when a fold added turns.** A re-entry into `work_on` with nothing new (after `dep_unsettled` or a preemption) emits no fold and does not bump `fold_count`.
- **The low-confidence note is appended to the creating turn's line only** (the flag is set when the request is created).
- **`request_restarted` carries `restarts` already incremented by the supervisor.** The reducer upserts the row, so applying a persisted event twice is idempotent (the contract for derived fields).
- **A done-callback on the agent task is the safety net for `on_agent_exit`.** A task cancelled before its first step never runs its `finally`; `on_agent_exit` is idempotent and is also called from the callback.
- **Process recovery treats lost agents like crashes**: `agent_crashed(error='process restart')`, then `request_restarted` for their unsettled requests (same restart accounting, so I5 exempts them), then reseeding. Per-chat settings and mode are restored from the chat's `run_started.config`, which `create_chat` always emits.
- **Seeding includes ended-but-unanswered requests** as their turns plus the `[R1 was cancelled]` / `[R1 failed]` note, so the note has a referent. Answered and unanswered-active requests follow spec 5.3 exactly.
- **`Decision` has two extra optional fields**, `low_confidence` and `default_reading`, set only by `default_decision` and copied onto the request the router creates.
- **Validation downgrades.** A target that is not a candidate goes to the default with no proposed target. NEW without @agent and CANCEL from a non-requester become CHATTER and keep the classifier's `method`; only the non-destructive default records `method='default'`.
- **Candidate order ties** (same `updated_t`) break by newest `origin_seq` first.
- **Model-call permits are global** (one semaphore per engine). This is the only thing chats share; it can reorder events of two chats within one instant, never across time.
- **`ts` is `datetime.now(UTC)`**, display only and injectable; `t` is always the loop clock.
- **Chat ids must not contain ':'** because request ids are `<chat_id>:<seq>`.

## Scenarios
- **`mock.oracle_overrides`** (new optional field): what the oracle says instead of `expect`, to script a classifier mistake in mock runs while `expect` stays the true label for the rules test and the router evals. Used by `cancel_after_answer` (the oracle says AMEND of the cancelled request; validation sends it to the default, which is CHATTER).
- **`reply_count.request` is optional**; omitted, it counts every reply in the run (`chatter_heavy`, `overload`, `burst`).
- **Message ids are unique across all chats of a scenario**, because `mock.work`, `expect_failures` and assertions name requests by message id. A single-chat scenario's chat id in the simulator is `main`.
- **Time cap** counts the default script (2.0 + 1.0 s) for messages with no `mock.work` entry.
- **`ambiguous_default`**: the low-confidence AMEND has no @agent and no reply-to, so the default uses the proposed valid target and makes a flagged FOLLOW_UP.

## Checker
- **L1 also fires when a simulator trace has no `run_finished` at all.** End-of-run checks (I3 settled, I6 every message classified, I12 all idle) run only for a chat whose trace ends in `run_finished(reason='quiescent')`.
- **I5's allowance adds `SUBMIT_DELAY_S`** (from `run_started.config`) to scripted work + barrier wait + 0.25 s, so fault-injection runs are not flagged.
- **I12's cap** is read per chat from `run_started.config.MAX_ACTIVE_THREADS_PER_CHAT` (default 8).
- **I11 and I5 need the scenario**; the binding between message ids and seqs is passed in, or derived from the trace by matching inbound messages to scenario messages by sender and text.
- **I6 "causes no reply"** is checked as: no request created from, amended by or cancelled by a CHATTER message, and no reply whose `reply_to` is that message.

## Simulator
- `VirtualTimeLoop` works as specified on CPython 3.12 (no fallback clock needed); `tests/unit/test_clock.py` pins the behaviour.
- The simulator's runner starts its own loop, so a server computes baselines with `asyncio.to_thread(metrics.baselines, scenario)`.
- The fuzzer limits kills to two per scenario (a third crash of one request fails it by design, which I11 would flag) and amendments to eight per request.
