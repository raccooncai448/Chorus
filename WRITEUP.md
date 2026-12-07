# Chorus: design writeup

Chorus lets one AI agent serve a busy group chat by working on many requests at once, while each
chat still receives a coherent, ordered stream of answers, including when a request is amended or
extended mid-flight. This document defends the design: the contract, the architecture that keeps
it, the judgment calls, the evidence, and the limits.

All figures in section 9 were produced by running the commands shown, on 2026-12-06. Nothing here
is typed from memory.

---

## 1. Assumptions and scope

### Assumptions

- **A chat is one shared channel.** Several people and the agent see every message. There are no
  private side conversations with the agent.
- **The system serves many chats, and ordering is per chat.** Guarantees are not per user and not
  global. Two chats share nothing except the global model-call permits.
- **The demo domain is a crypto trading group chat with mock market data.** `MarketData` is a
  deterministic provider: every value is a pure function of (asset, day, hour) and a fixed seed,
  derived with `hashlib.sha256`. Runs are reproducible and need no third-party API.

### Out of scope (named, not built)

| Not built | Why it is out |
| --- | --- |
| Distributed deployment, message brokers, multiple processes | The contract is per chat and one event loop keeps it cheaply. Scaling is described in section 12. |
| Real chat platform adapters (Slack, Telegram) | The web app is the chat. Ingest is one function, so an adapter is a thin layer later. |
| Token-by-token streaming of answers | Replies are posted whole. See the decision in section 5. |
| Peer-to-peer messaging between agents | The contract does not need it. See section 8. |
| Authentication and multi-tenant security | A demo system; no identity model beyond persona names. |

### Three modes, one engine

The engine code (ingest, router apply, harness, sequencer, supervisor) is the same in all three
modes. Only the clock, the classifier and the brain are injected (`Engine(...)` takes
`classifier_factory`, `brain_factory` and `tool_runner`; the clock is the event loop).

| Mode | Clock | Router | Agent brain | Used for |
| --- | --- | --- | --- | --- |
| Simulator | Virtual (jumps to the next timer) | Oracle from scenario labels | Scripted `MockBrain` | Tests, fuzzing, invariant proof |
| Server, mock | Real | Oracle, or a heuristic for typed messages | Scripted `MockBrain` | Demo with no key or network |
| Server, live | Real | Rules, then Claude | Claude with tools | The real thing |

This is what makes the simulator evidence meaningful: the control flow it exercises is the control
flow that runs live.

---

## 2. The contract

Every run, in every mode, must satisfy the invariants below. The invariant checker
(`src/chorus/sim/invariants.py`) is a pure function over the recorded event trace; it rebuilds
state with the same reducer the engine uses and asserts each invariant event by event.

### Definitions

| Term | Meaning |
| --- | --- |
| Inbound message | A chat message from a person. |
| Reply | A chat message from the agent. |
| seq | The per-chat sequence number given to every chat message, inbound or reply, in arrival order, starting at 1. |
| Request | One unit of asked-for work, with one version and one final outcome. |
| Version of a request | The seq of the latest inbound message that created or amended it. Versions increase but are not consecutive. |
| Stamp of an answer | The request version the agent had folded in when it produced the answer. The harness sets the stamp; the model never does. |
| Reply kinds | `answer` (first answer to a request), `correction` (a later replacement answer), `cancel_ack`, `failure`. |
| Settled | A request that is cancelled or failed, or whose latest answer or correction has stamp equal to its version. |
| Barrier of a submission | The seq of the latest inbound message in the chat at the moment the agent submits. |

### What "ordered" means

All four of:

1. Independent requests are answered in completion order, not arrival order. That is the point of
   concurrency.
2. Within a dependency chain, replies come in causal order (I4).
3. Per request, the answer comes before any correction, and posted stamps strictly increase.
4. No reply reflects an older version of a request than the one current when it was submitted (I2).

### What "coherent" means

Every reply is threaded to the request it answers and names its addressee. A correction is a
complete replacement answer that begins "Updated:" and says what changed. A message never gets two
competing answers.

### "Amended" and "extended"

The brief's two words map to two router outcomes. A change or added scope on the same deliverable
is an **AMEND**: same request, new version. A new deliverable that leans on an earlier one is a
**FOLLOW_UP**: a new request in the same thread, with `depends_on` set.

### Invariants

I2, I3's uniqueness rules, I4 and I9 apply to kinds `answer` and `correction` only.

| Id | Invariant | Checkable statement | Why it is there |
| --- | --- | --- | --- |
| I1 | Attribution | Every reply carries a `request_id`. An answer's `reply_to` is the originating message; a correction's is the previous answer or correction; a cancel ack's is the cancelling message; a failure's is the originating message. | In a channel with several conversations interleaved, threading is the only thing that tells a reader which question a reply answers. This is "coherent" made checkable. |
| I2 | No stale replies | For every posted answer or correction with stamp v for request R: v equals R.version at `reply_posted`, and every inbound message with seq at most the submission's barrier has a `message_classified` event earlier in the trace. | The core promise under amendment. It also pins down exactly which messages a reply must reflect, so the guarantee is bounded rather than "eventually". |
| I3 | One outcome, monotonic | At quiescence every request is settled. At most one reply per (request_id, stamp); at most one `answer` per request; stamps posted for a request strictly increase. | No dropped requests, no duplicate or competing answers, and corrections only ever move forward. Uniqueness on (request, stamp) is also what makes crash recovery safe to redo. |
| I4 | Causal order | If R depends on D, then where R's answer or correction is posted, D is settled. | A follow-up ("same for SOL") is unreadable before, or against an outdated version of, the answer it leans on. |
| I5 | No head-of-line blocking | Mock mode. An undisturbed thread-root request that started within 0.05 s of creation is answered within its scripted work time, plus the barrier wait, plus 0.25 s. | Proves the concurrency claim: a slow request elsewhere in the chat costs a fast one nothing. Without it a serial system would pass every other invariant. |
| I6 | Every message routed once | Every inbound message has exactly one `message_classified`. A CHATTER message creates no request and causes no reply. | The barrier wait depends on the router classifying everything; and the agent must not answer banter. |
| I7 | Terminal states are final | Status changes at most once, from active to cancelled or failed. At most one `cancel_ack` or `failure` per request. No answer or correction afterwards. | "Never mind" has to mean it. A late answer to a cancelled request is the most visible incoherence there is. |
| I8 | Log integrity | Per chat: seq strictly increases with no gaps; event ids strictly increase; t never decreases. | Every other invariant is checked over the log, and versions are seqs. If the log is not a clean total order, nothing else means anything. |
| I9 | Content matches stamp | Mock mode. An answer's text equals the canonical rendering of the request's turns with seq at most its stamp. | I2 only checks the stamp number. I9 checks that the content really was built from the turns the stamp claims, so a harness that stamps optimistically is caught. |
| I10 | One agent per thread | At every event, each thread has at most one live agent. | Two agents on one thread would produce competing answers and split the context that follow-ups rely on. |
| I11 | No unexpected failures | Mock mode. No `request_failed` unless the scenario declares it in `expect_failures`. | Failures must be loud: a deadline that quietly fails a stuck request would make every other invariant pass by hiding the bug. |
| I12 | Cap respected | At every event, the number of agents in a chat with phase thinking, tool or submitting is at most `MAX_ACTIVE_THREADS_PER_CHAT`. At quiescence every live agent is idle. | Backpressure is real, and no agent is left running or holding a slot when the system claims to be done. |
| L1 | Liveness | Simulator only. The run reaches quiescence before its time cap. | Safety invariants are trivially satisfied by a system that posts nothing. L1 rules out deadlock, including in the barrier wait. |

---

## 3. Architecture

**One process, one asyncio event loop, one writer.** Every state change goes through
`store.emit(event)`, which applies the event to in-memory state with a pure reducer
(`state.apply`), persists it to SQLite, and fans it out to subscribers (the WebSocket feed, the
trace recorder). The events table is the source of truth; all other state is a fold of it.

```
 person sends message
        |
        v
   +---------+   message_logged
   | Ingest  |------------------------------+
   +---------+                              |
        | per-chat queue, seq order         v
        v                             +-----------+
   +---------+  request_created       |  Event    |  apply -> persist -> fan out
   | Router  |  request_amended  ---> |  store    |-----> WebSocket feed (UI)
   +---------+  request_cancelled     | (SQLite)  |-----> trace file
        | wake-up signal              +-----------+
        v                                   ^
   +-------------------+                    |
   | Agents            |  agent and tool    |
   | one per thread    |  events -----------+
   | (brain + harness) |
   +-------------------+
        | submit(request_id, stamp, text)
        v
   +-----------+  gate_verdict, reply_posted
   | Sequencer |------------------------------> Event store
   +-----------+
        ^
        | crashes, deadlines, spawning
   +------------+
   | Supervisor |
   +------------+
```

### Components

| Component | File | Owns | Emits |
| --- | --- | --- | --- |
| Ingest | `ingest.py` | Logging a message the instant it arrives, before classification | `message_logged` |
| Router | `router/router.py`, `rules.py`, `classifier.py`, `llm_classifier.py` | Classifying each inbound message (NEW, AMEND, FOLLOW_UP, CANCEL, CHATTER) and applying it to the board; one worker per chat, strictly in seq order | `message_classified`, `request_created`, `request_amended`, `request_cancelled`, `agent_woken` |
| Agent | `agents/harness.py` + a brain (`mock_brain.py` or `llm_brain.py`) | The work on one thread, and that thread's context | `request_started`, `agent_phase`, `agent_folded`, `agent_retired`, `tool_*`, `answer_drafted` |
| Sequencer | `sequencer.py` | The gate. It is the only component that posts replies | `answer_submitted`, `gate_verdict`, `reply_posted` |
| Supervisor | `supervisor.py` | Spawning, crash handling, deadlines, router-worker restarts, process recovery | `agent_spawned`, `agent_crashed`, `request_restarted`, `request_failed` |

### Requests, threads and agents

- A **request** is the unit of accountability: one version, one final outcome.
- A **thread** is a root request plus its follow-ups. Requests in one thread are worked serially,
  in creation order.
- An **agent** owns one thread and is the unit of context. It persists while its thread is active
  (`KEEP_ALIVE_S`, default 120 s after going idle), so a follow-up or late amendment goes to the
  agent that did the work.
- An agent's durable state is **the board**: the `requests` and `threads` maps, a projection of
  the log. If an agent retires or crashes, its replacement's conversation is seeded from the board
  record of its thread (`Conversation.seeded`).
- Different threads run concurrently. That is where the parallelism comes from.

An agent is a **harness** driving a **brain**. The harness is deterministic code: the loop, the
wake-ups, the stamps, the gate protocol. The brain decides the next action (`ToolCalls`, `Submit`
or `Abandon`). The model never sets a stamp and never posts; it can only ask the harness to submit.

### The wake-up is a signal; the board is the truth

A wake-up carries no content. On every wake and at every step boundary the harness compares the
board's version of its request with what it has applied, and folds in the turns it has not seen.
Two consequences: rapid amendments coalesce for free (three amendments inside one step become one
fold), and a missed signal cannot lose an amendment while the agent lives. The loop clears the
wake flag, then reads the board, then waits, in that order, so a wake that lands between the read
and the wait is not lost.

### Concurrency discipline

This is the rule that makes the design correct, and it is small enough to state in four lines:

1. Python runs one coroutine at a time. A block of code with no `await` in it is atomic.
2. Every state change is a synchronous call to `store.emit(...)`. No component mutates state
   directly; `state.apply` is the only code that writes `ChatState`.
3. The four decision points are each one synchronous block: the router's `apply`, the sequencer's
   `_gate_and_post`, the agent's `try_retire`, and the supervisor's `on_agent_exit` (also `fail`,
   `check_deadlines`, `recover` and ingest's `post_message`).
4. Anything slow (model calls, tool calls, sleeps) happens outside those blocks.

The rule is enforced, not just followed:

- Each such function is marked `@atomic` (`store.py`). The decorator raises at decoration time if
  given a coroutine function, and runs the call inside `store.batch()`.
- Inside a batch, each emit applies to memory at once, so later lines in the block see the new
  state. The SQLite writes commit as one transaction when the outermost batch exits, and
  subscribers are notified after the commit. Batches nest.
- Subscribers are synchronous callbacks. A subscriber that calls `emit` raises.
- A unit test (`tests/unit/test_store.py::test_atomic_functions_contain_no_await`) walks the AST
  of every `@atomic` function and fails on `Await`, `AsyncFor`, `AsyncWith` or a nested async
  function, and asserts that the required functions are in fact registered as atomic.

There are no locks in the engine. The only cross-task primitives are a per-chat `asyncio.Queue`
(router input), a per-chat `asyncio.Event` (router caught up), a per-agent `asyncio.Event`
(wake), the `WorkSlots` FIFO, and one global `asyncio.Semaphore` for model calls.

### Backpressure

`WorkSlots` caps the threads being worked per chat (`MAX_ACTIVE_THREADS_PER_CHAT`, default 8),
FIFO among waiters. A thread holds its slot from its first request until it has nothing unsettled,
including across a preemption, so an amended thread is not sent to the back of the queue. The
serial baseline in the demo is the same code with the cap set to 1.

---

## 4. Why a stale answer cannot pass the gate

**The point:** an answer is posted only if its stamp equals the request's version at the instant
of posting, and that instant is not reached until the router has classified every message that
arrived before the agent submitted. The check and the post are one synchronous block.

The code, in full (`sequencer.py`):

```python
async def submit(self, agent_id, request_id, stamp, text) -> Verdict:
    barrier = state.last_inbound_seq                 # (1) snapshot, read synchronously on entry
    self.store.emit(answer_submitted(..., stamp=stamp, barrier=barrier))
    while state.routed_seq < barrier:                # (2) wait for the router to reach the barrier
        rt.caught_up.clear()
        await rt.caught_up.wait()
    return self._gate_and_post(request_id, stamp, text)   # (3) no await between the check and this call

@atomic
def _gate_and_post(self, request_id, stamp, text) -> Verdict:
    r = state.requests[request_id]
    if r.status != "active":      return verdict("dropped")
    if stamp != r.version:        return verdict("stale")
    if dep and not dep.settled:   return verdict("dep_unsettled")
    if r.emitted == stamp:        return verdict("duplicate")
    ...emit gate_verdict(ok); emit reply_posted(...)
```

The argument, step by step. Take a message M with seq m that would change request R, logged
before the agent submits an answer with stamp v that does not include M.

1. **The barrier snapshot captures M.** `last_inbound_seq` is advanced by the reducer inside
   ingest's atomic block, the moment M is logged. `submit` reads it synchronously on entry, so
   m <= barrier. No timing assumption is involved: "arrived before submission" is defined by event
   order in the log, not by clocks.
2. **The wait for `routed_seq` guarantees M has been applied.** The router handles one message at
   a time, in seq order. `routed_seq` is set by `message_classified`, which is emitted in the same
   atomic block (`Router.apply`) as the `request_amended` it causes. So `routed_seq >= barrier`
   implies M's effect on the board, including any bump to in-flight dependents, is already there:
   R.version >= m.
3. **The gate and the post are one atomic block.** After the loop condition is seen false there
   is no `await` before `_gate_and_post`, and none inside it. It reads `r.version`, compares, and
   emits `reply_posted` without yielding. Nothing can change the version between the comparison
   and the post, so "v equals R.version at the `reply_posted` event" (I2) holds by construction.
4. **Versions only increase.** A version is a seq. Since the agent had not folded M, v < m <=
   R.version, the comparison fails, and the verdict is `stale`. The harness then folds the new
   turns, the brain revises, and the agent submits again with the new stamp.

Three further properties follow.

- **The gate is stricter than the promise.** A message that arrives after the barrier but is
  classified before the gate runs also bumps the version and is also refused. The contract only
  requires refusing messages at or below the barrier; the code never posts against any version
  but the current one.
- **A message that arrives after the post produces a correction.** The amendment makes the request
  unsettled again; `wake_or_spawn` wakes the live agent or spawns a seeded one; the next submit
  passes the gate with `emitted` set, so its kind is `correction`, threaded to the previous answer.
- **The wait cannot deadlock.** It covers only messages that had already arrived. The router
  worker always reaches `apply`: classification is wrapped in `asyncio.wait_for(ROUTER_TIMEOUT_S)`
  and any exception becomes the non-destructive default. The router never waits on an agent or on
  the sequencer, so there is no cycle. If the worker task ever exits, the supervisor's
  done-callback restarts it and re-enqueues every inbound seq above `routed_seq`.

The gate is the last of two lines of defence, and rarely the one that fires. Most amendments are
caught earlier, at a step boundary, where the harness sees a newer version on the board and folds
it in (an `agent_folded` event, never a `gate_verdict`). If the brain's action at that boundary
was a `Submit`, the harness discards the draft without submitting. Only a message that is logged
but not yet classified when the agent submits reaches the gate as a stale answer. In the 500-seed
fuzz run below that is 8,002 folds against 27 stale verdicts.

The same block gives the other ordering properties: `dep_unsettled` enforces I4, `duplicate`
enforces at most one reply per (request, stamp) and is what makes redone work after a crash
harmless, and `dropped` enforces I7.

---

## 5. Decisions and their reasons

These are the choices the spec fixed, each with a one-line reason. The last two come from the
spec's component sections.

| Decision | Reason |
| --- | --- |
| **Versions are logical.** A version is the seq of the latest creating or amending message. Wall-clock time is recorded for display and latency only; event id order breaks ties. | Clock comparisons are where ordering bugs live. A seq is assigned once, by the single writer, and gives a total order that survives restarts and can be checked from the log alone. |
| **"Stale" is defined by the barrier.** A reply is stale if a message that arrived before the agent submitted would have changed it. A message that arrives after submission produces a correction. | Without a cut-off, "never stale" is unimplementable: someone can always amend one instant after posting. The barrier makes the guarantee precise, bounded, and checkable (I2). |
| **The default is non-destructive.** On low confidence, timeout or error the router chooses NEW (if `@agent`), else a flagged FOLLOW_UP, else CHATTER. It never amends or cancels. | The costs are asymmetric. A wrong FOLLOW_UP costs one extra reply. A wrong AMEND silently changes someone's answer; a wrong CANCEL discards it. |
| **Latest amendment wins.** When two people amend a request in conflicting ways, the later message decides; the reply credits everyone who amended. | The only rule that needs no arbitration and that everyone in the chat can predict. Crediting makes the override visible, so the overridden person can object. |
| **Non-participants must address the agent.** Someone with no part in a request must use reply-to or `@agent` to affect it; otherwise their message is chatter (rule R1). | In a busy chat most messages are not for the agent. Letting unaddressed bystander text alter another person's request is the destructive error, at scale. |
| **Dependents are bumped only while in flight.** An amendment bumps the version of dependents that have no answer yet. An answered dependent is left alone. | An in-flight follow-up is about to be computed from its parent, so it must see the change. Re-answering everything ever derived from a request would turn one amendment into a cascade of corrections nobody asked for. |
| **Whole replies, no streaming.** | A reply must pass the gate as a unit. A half-streamed answer cannot be refused, and two streams into one channel interleave. Whole messages make "two replies cannot interleave" trivially true. |
| **One conversation per thread.** All requests in a thread share one agent conversation. | A follow-up ("same for SOL") is only answerable with the parent's context. Sharing the conversation is the cheapest way to carry it, and a correction is written by the agent that wrote the answer. |
| **Requests in a thread are worked serially**, in creation order. | A follow-up needs its parent's result (I4), and one conversation cannot be advanced by two model calls at once. Parallelism comes from having many threads. |
| **Failures are loud.** An undeclared `request_failed` (I11) or a run that does not reach quiescence (L1) is a violation. Every failure also posts a visible `failure` reply. | A deadline that quietly fails a stuck request would make a deadlock look like a pass. The safety net must not be able to hide the bugs it catches. |
| **A cancel after an answer is honoured.** The request gets the ack and no further corrections. Dependents of a cancelled or failed request keep running and are told through the conversation. | The requester's last word stands (I7). A follow-up is its own deliverable with its own requester intent; cancelling the parent does not withdraw it. |
| **When unsure between AMEND and FOLLOW_UP, the classifier picks FOLLOW_UP and lowers its confidence.** | The same asymmetry as the default, applied inside the model prompt. |

---

## 6. Where the spec was open: choices made

The spec asked for the simplest option that keeps the contract true, recorded here. Grouped by
area; each line is the choice and its reason.

### Engine

| Choice | Reason |
| --- | --- |
| The deadline watchdog only times requests whose thread currently holds a work slot (`slots.holds`). | The spec exempts requests that never started. A request that started, then lost its agent or was amended after its answer, can be queued for a slot again; failing it for waiting would be a quiet failure of a merely queued request. |
| The watchdog fails the request but does not cancel the running tool call. | It wakes the agent, which sees the terminal status at its next step boundary, as `fail` does everywhere else. In the `deadline` scenario the failure reply is posted at t=5 and quiescence comes when the 20 s step returns. |
| `in_flight_dependents` is transitive only through in-flight dependents. | An answered dependent is left alone by decision, so nothing hanging off it has changed either. |
| Validation runs against the candidate list as it is after the classifier returns. | A request can fail or be cancelled while the model is thinking; an AMEND or CANCEL of it must not be applied. The order of checks is unchanged. |
| `work_on` returns at once, before `request_started`, if the request ended or settled while the agent waited for a slot. | Otherwise a cancelled request would be shown as "working". |
| `agent_folded` is emitted only when a fold added turns. | A re-entry into `work_on` with nothing new (after `dep_unsettled` or a preemption) must not bump `fold_count`, which the mock brain uses to schedule rework. |
| The low-confidence note is appended to the creating turn's line only. | The flag is set when the request is created; repeating it on later amendments would mislead the model. |
| `request_restarted` carries `restarts` already incremented. | The reducer only upserts rows, so applying a persisted event twice is idempotent. |
| A done-callback on the agent task backs up `on_agent_exit`, which is idempotent. | A task cancelled before its first step never runs its `finally`. |
| Process recovery treats lost agents as crashes: `agent_crashed(error='process restart')`, then `request_restarted`, then reseeding. Per-chat settings and mode are restored from the chat's `run_started.config`. | One code path and one restart budget for both kinds of loss. |
| Seeding includes ended-but-unanswered requests as their turns plus the `[R1 was cancelled]` or `[R1 failed]` note. | The note needs a referent. Answered and unanswered-active requests follow the spec exactly. |
| `Decision` has two extra optional fields, `low_confidence` and `default_reading`. | Set only by `default_decision` and copied onto the request the router creates. |
| A target that is not a candidate goes to the default with no proposed target. NEW without `@agent` and CANCEL from a non-requester become CHATTER and keep the classifier's `method`. | Only the non-destructive default records `method='default'`, so the events tab shows exactly when nothing understood the message. |
| Candidate order ties (same `updated_t`) break by newest `origin_seq` first. | Determinism. |
| Model-call permits are global: one semaphore per engine. | This is the only thing chats share. It can reorder events of two chats within one instant, never across time. |
| `ts` is `datetime.now(UTC)`, display only and injectable; `t` is always the loop clock. | Correctness never reads wall time. |
| Chat ids must not contain `:`. | Request ids are `<chat_id>:<seq>`. |
| `gate_verdict` carries an optional `dep` field. | So the UI can say which dependency a `dep_unsettled` refusal waited on. |
| The harness closes open tool calls before failing a request on `Abandon`. | Every exit path from `work_on` must leave the conversation valid for the next request in the thread. |

### Scenarios

| Choice | Reason |
| --- | --- |
| `mock.oracle_overrides` (new optional field): what the oracle says instead of `expect`. | Scripts a classifier mistake in mock runs while `expect` stays the true label for the rules test and the router evals. Used by `cancel_after_answer`: the oracle says AMEND of the cancelled request; validation sends it to the default, which is CHATTER. |
| `reply_count.request` is optional; omitted, it counts every reply in the run. | Used by `chatter_heavy`, `overload` and `burst`. |
| Message ids are unique across all chats of a scenario. A single-chat scenario's chat id in the simulator is `main`. | `mock.work`, `expect_failures` and assertions name requests by message id. |
| The time cap counts the default script (2.0 + 1.0 s) for messages with no `mock.work` entry. | So L1 is not tripped by unscripted requests. |
| In `ambiguous_default`, the low-confidence AMEND has no `@agent` and no reply-to. | The default then uses the proposed valid target and makes a flagged FOLLOW_UP, which is the branch the scenario exists to show. |

### Checker

| Choice | Reason |
| --- | --- |
| L1 also fires when a simulator trace has no `run_finished` at all. End-of-run checks (I3 settled, I6 every message classified, I12 all idle) run only for a chat whose trace ends in `run_finished(reason='quiescent')`. | A truncated trace must not pass, and must not be blamed for being unfinished twice. |
| I5's allowance adds `SUBMIT_DELAY_S` (from `run_started.config`). | Fault-injection runs are not head-of-line blocking. |
| I12's cap is read per chat from `run_started.config.MAX_ACTIVE_THREADS_PER_CHAT` (default 8). | The cap is a per-chat override. |
| I11 and I5 need the scenario; the binding between message ids and seqs is passed in, or derived from the trace by matching sender and text. | The checker stays a pure function of the trace plus the scenario. |
| I6 "causes no reply" is checked as: no request created from, amended by or cancelled by a CHATTER message, and no reply whose `reply_to` is that message. | A concrete reading of "causes". |

### Simulator

- `VirtualTimeLoop` works as specified on CPython 3.12; no fallback clock was needed.
  `tests/unit/test_clock.py` pins the two asyncio internals it relies on.
- The runner starts its own loop, so a server computes baselines with
  `asyncio.to_thread(metrics.baselines, scenario)`.
- The fuzzer limits kills to two per scenario (a third crash of one request fails it by design,
  which I11 would flag) and amendments to eight per request.

### Live-model layer

| Choice | Reason |
| --- | --- |
| Prompt caching is on. The classifier caches its system prompt and tool; the brain caches tools and system prompt, plus the conversation prefix through the top-level automatic breakpoint. | The classifier's prefix is identical on every call, and a tool loop re-reads its conversation on every step. Minimum cacheable prefix on these models is 512 tokens per the docs. Hit rates were not measured. |
| "Text only, first time for this request" is tracked per request label and resets whenever the model produces a tool call. | The rule means "twice in a row", not "twice ever". |
| Text-only with no visible text at all (for example only a thinking block): nudged once, then `Abandon('no answer produced')`. | Never post an empty answer. |
| A `submit_answer` whose input lacks `request` or `text` gets an error result and the model is called again inside the same `next_action`; one `next_action` makes at most 4 model calls, then `Abandon('no usable action from the model')`. | Bounded self-repair without charging the harness's step budget. |
| `submit_answer` together with other tools: every submit gets the "on its own" error and the other tools run. | An answer written before its data arrived is not an answer. |
| Tool names are matched case-insensitively and tickers are normalised (`eth`, `$ETH`). | The docs note the agent model occasionally varies the case of a tool name. |
| Server-side refusal `fallbacks` are not enabled. | The spec maps a refusal to `Abandon`, and a fallback model cannot read the conversation's thinking blocks. Worth revisiting if refusals ever show up on market questions. |
| The classifier's user content adds one line: which candidate requests the sender has a part in. Seconds since last activity are measured from the new message's `t`. | The "belongs to" relation matters to the three questions; `Classifier.classify` is not given a clock. |
| Market data: "today" is fixed at epoch day 20454 (2026-01-01), injectable; spot values are read at hour 12; funding rates are percent per hour; a series longer than 30 rows is returned as 30 contiguous mean buckets; calls rejected for bad arguments cost no simulated latency. | Determinism and a bounded tool result. |
| Eval case format adds `expect.accept_targets`, used once (`follow_up_chain`'s "and AVAX", where either request in the thread is an equivalent parent). The `ambiguous_default` eval case expects the applied FOLLOW_UP. | What is scored is the decision the router would apply after validation and the default, since that is what reaches a request. |

### Server, scenario player, CLI and traces

**ScenarioPlayer (src/chorus/player.py; also importable as chorus.scenarios.ScenarioPlayer)**

- **Lives in its own module.** It imports the engine, and `scenarios.py` is imported by parts of the engine; `chorus.scenarios.ScenarioPlayer` resolves lazily so the layout in spec 7 still holds.
- **`speed` divides message times and mock step durations, not the scripted router latency.** The spec lists only the first two. The stale race in `worked_example` and `stale_race` is a 0.1 s window on each side of the submission; divided by 16 it is 6 ms and real-clock timer jitter closed it in 4 of 12 runs. With the latency left at its scripted 0.2 s the refusal showed in 12 of 12 runs at 8x and at 16x.
- **A `live_after` trigger that can no longer fire is sent at quiescence.** If the model takes another path (for example it answers without the tool call a trigger waits for), the chat goes quiet with messages still pending. The player then sends the earliest pending one at once instead of hanging; the run still ends in `run_finished(quiescent)`.
- **Time cap.** A run that has not reached quiescence after the simulator's cap (scaled by speed) plus 30 s (mock) or 300 s (live) is closed with `run_finished(reason='time_cap')`.
- **`live.router: oracle` turns the rules off for that chat** and uses the scenario labels, with the LLM classifier as the fallback for typed, unlabelled messages. Agents stay real.
- **A live run with no LiveKit uses scripted brains and oracle labels.** This is what the `live_after` unit test runs: live timing, no network.
- **Multi-chat scenarios** create one chat per `chats:` entry; the API returns the first chat's id.
- **A mock scenario chat keeps the heuristic as the oracle's fallback**, so a message typed into a scenario run is classified (`method: heuristic`) and answered with the default script.

**API (src/chorus/api)**

- **Validation errors are 400 with a string `detail`**, not FastAPI's 422 with a list, because the spec says errors are `{detail: string}`.
- **Live requests when live is unavailable are 409** with the probe's reason in `detail`. A scenario with `live_ok: false` run live is 400.
- **`GET /api/config` has one extra field, `live_detail`** (the probe result in words).
- **WebSocket ping.** Two layers: uvicorn's protocol ping every 15 s, and an application frame `{"type":"ping","t":...}` after 15 s without an event (it has no `eid`, which the web client already skips). The second works through proxies and in tests.
- **No gaps or duplicates on (re)connect**: the socket subscribes and reads the backlog with no await between the two, so each event is in exactly one of them.
- **Unknown chat on the WebSocket**: accepted, then closed with code 4404.
- **`eid` in the message response** is the eid of that message's `message_logged` event.
- **Kill returns 404** when the chat or a running agent of that id does not exist.
- **The model probe blocks startup** (two small calls, bounded by its own timeout) so `/api/config` is right from the first request. `chorus serve --mock` (used by `make e2e`) skips it.
- **Baselines are computed in the lifespan before the server accepts requests** (32 simulator runs, well under a second), so `/api/scenarios` never shows nulls for a scenario that has an answerable request. `cancel_midflight` has no answer, so its medians are null.
- **The fresh database is made in the lifespan** (the file is removed unless `--recover`), so it also holds under `--reload`.
- **Recovery (`--recover`)** restores each chat with factories chosen by the mode it started in. A recovered scenario chat has lost its player and bindings: it continues with the heuristic and default scripts, and gets no `run_finished`.
- **Static files**: `web/dist` is served at `/` when it exists (or `--static DIR`), unknown paths fall back to `index.html`, unknown `/api/*` paths are a JSON 404.
- **Traces** are read from `traces/` on each request (cached by mtime); `name` is the file stem, split at the last dot into scenario and tag.

**CLI and Makefile**

- **`chorus record`** runs on a fresh in-memory engine (it never touches `data/chorus.db`), serialises each event as it is committed, writes the file, then runs the checker; exit status 1 on a violation or a run that did not end quiescent. It accepts the scenario as a positional or `--scenario`. `--tag` defaults to the mode, or `serial` with `--serial`.
- **`make record SERIAL=1 TAG=serial`** is how `burst.serial` was made; `SPEED=n` is passed through.
- **`make e2e`** picks a free port (override with `E2E_PORT`), starts `chorus serve --mock` with its own database `data/e2e.db`, waits for `/api/config`, runs Playwright with `CHORUS_BASE_URL`, and stops the server on exit. The server log is `data/e2e-server.log`.
- **`chorus serve`** has two extra flags: `--mock` and `--db PATH`.

**Recorded traces**

- No scenario file needed tuning: with the shipped `live:` settings (TOOL_LATENCY_SCALE 2.0, SUBMIT_DELAY_S 1.5) two consecutive live runs of `worked_example` lasted 55.3 s and 55.2 s and both showed the fold (version 1 to 4 mid-work), the refusal (stamp 4, version 8) and the correction (stamp 10). The first is the committed trace.
- The refusal is not left to chance in live runs: the amendment is sent on `answer_drafted`, the submit delay holds the answer for 1.5 s, and the barrier makes the gate wait until that amendment is classified.

**Frontend changes made during integration**

- `Transport.tsx`: a range input snaps to its 0.01 step, so pressing End stopped up to 10 ms before the end of a real trace and hid the last events (the correction at 29.905 s). Within one step of the end now means the end.
- `MetricsBar.tsx`: the simulated serial and concurrent medians are divided by the speed of a mock run, so they are on the same clock as the measured median beside them.

---

## 7. Where the Claude API docs disagreed with the spec

The spec said its API details were from memory and to follow current documentation. This was
checked on 2026-12-06 against the docs and confirmed with real calls per model, using `anthropic`
2.17.0. The docs were followed in every case.

| Spec said or assumed | What is true now | What the code does |
| --- | --- | --- |
| "Lowest-variance settings the model accepts" (implying `temperature=0`) | `temperature`, `top_p` and `top_k` are gone: a 400 on both models per the docs, and the installed SDK no longer has the parameters (a `TypeError` before any request is sent). | No sampling parameters anywhere. The classifier holds variance down with a forced tool call, a strict enum schema, `thinking: disabled` and `output_config.effort: "low"`. |
| A forced `tool_choice` may or may not work with default thinking | Router model `claude-haiku-5-5`: accepted, and a forced call skips thinking. Agent model `claude-sonnet-5-5`: `tool_choice` of type `tool` or `any` is a 400. | Forced `tool_choice` only on the router model. The brain runs on `auto` and uses the spec's nudge when a turn ends without `submit_answer`. |
| Agent `max_tokens` 1500 | Thinking is on by default, cannot be disabled on the agent model, and thinking tokens count toward `max_tokens`. | Agent `max_tokens` is 4096 with `effort: "low"` and adaptive thinking, so a reply is not cut off before any visible output. Answer length is controlled by the system prompt. |
| "Drop the truncated assistant message" after a cut-off | Returned `thinking` blocks are tied to an unedited history; changing or removing an earlier turn can be rejected. Thinking blocks must be sent back unchanged. | History is append-only. The brain appends a response only once it has decided to keep it, so a cut-off or refused reply never enters the conversation and nothing is ever removed. Empty text blocks are dropped because the API rejects them. |
| `usage.input_tokens` is the context size | With prompt caching, `input_tokens` counts only the uncached tail. | The brain records `input_tokens + cache_read_input_tokens + cache_creation_input_tokens`, so `AGENT_CONTEXT_TOKEN_LIMIT` still measures the whole context. |
| Stop reasons "refusal or any other" | Current values: `end_turn`, `tool_use`, `max_tokens`, `stop_sequence`, `pause_turn`, `refusal`, `model_context_window_exceeded`. A refusal is an HTTP 200 with possibly empty content. | `end_turn`, `tool_use` and `stop_sequence` are read by content; `max_tokens` is the cut-off path; everything else, including values not yet invented, is `Abandon(<stop reason>)`. |

One operational consequence: if `ROUTER_MODEL` is ever pointed at a model that rejects forced tool
use, every classifier call will 400 and every message will fall to the non-destructive default.
The system stays safe but stops understanding amendments. Keep the router on a model that accepts
a forced tool call.

Confirmed as the spec had it: the model ids `claude-haiku-5-5` and `claude-sonnet-5-5` exist and
answer; every `tool_use` needs a `tool_result` in the very next user message, with results before
any text (text first is a 400), which is exactly what `Conversation.flush()` and `validate()`
enforce; `strict: true` tool schemas with `additionalProperties: false` are accepted by both
models, including the nullable `target` of `classify`.

Observed live behaviour of the brain, from one scripted run against the real agent model (new
request, an update during a pending tool call, a stale refusal with a further update, a later
correction, then a low-confidence follow-up for an unsupported asset): 8 model calls of roughly
1.5 to 4.6 s each, ending at about 7,900 context tokens. The model refetched for the 30-day
update, credited Carol, began the correction with "Updated:", stated its reading of the unsure
message and said XRP is unsupported. No thinking blocks were returned at `effort: "low"`.

---

## 8. Relation to "On the Nature of the Swarm"

The brief names the post as background. The design takes its central argument and declines two of
its mechanisms.

### Adopted

| Idea | How it appears here |
| --- | --- |
| Agents persist and keep their context | An agent owns a thread for as long as the thread is active. A follow-up or amendment goes to the agent that did the work, not to a fresh worker handed a summary. |
| Shared state is the single source of truth | The log and its projection, the board. Agents coordinate only through it: a wake-up carries no content, a replacement agent is seeded from it, and recovery is a fold of it. |
| No root holding everyone's context | No component holds more than one thread's task context. There is no orchestrator that reads every answer or plans every request. |

**The router and the sequencer are not a root.** A root, in the sense the post argues against,
is a coordinator that accumulates everyone's task context and becomes both the bottleneck and the
point where context is lost. The router is stateless: its input is the candidate list (capped at
12) and the last six messages, bounded by the cap and not by chat length. The sequencer compares
two integers and a status. Neither reads an answer's content or knows what any request is about.
They own classification, ordering and delivery; task context lives only in agents.

### Left out, and why

| Mechanism | Why it is not here |
| --- | --- |
| Peer-to-peer coordination between agents | The contract does not need it. The only cross-request relation is "this follow-up leans on that request", and the design places both in one thread, served by one agent. Cross-thread ordering is the sequencer's job and needs no conversation. Peer messaging would add a second channel of truth beside the board, which is exactly what the invariants are checked against. |
| Agents spawning sub-agents | Also not needed by the contract. The only fan-out is concurrent tool calls within one step. A sub-agent that could post would need its own gate protocol; one that could not is stretch item S4, deliberately scoped so children are not on the board and never call the sequencer. |

---

## 9. Verification evidence

Correctness is shown by running the real engine on a virtual clock and checking every invariant
over the trace, across scripted scenarios, a race sweep and a fuzzer. All commands below were run
on 2026-12-06 from the repo root.

### Test suite

```
$ make test
ruff: All checks passed!   mypy: no issues found in 40 source files
pytest: 430 passed   vitest: 51 passed (3 files)
$ make e2e
1 passed (Playwright smoke test, mock mode, speed 8)
```

The 430 Python tests are the 405 unit and simulator tests in the table below plus 25 API tests
(`tests/api/`: WebSocket round trip and reconnect with `since`, a scenario run end to end on the
server, the kill endpoint, a bad `reply_to`, `ScenarioPlayer` `live_after` triggers, and the
checker over every committed trace).

| Area | Tests | What it covers |
| --- | --- | --- |
| `tests/sim/test_scenarios.py` | 84 | All 16 scenarios: zero violations, every assertion, determinism, the worked-example timeline to 0.01 s, rebuild equals live state |
| `tests/sim/test_invariants_negative.py` | 34 | Hand-built bad traces, at least one per invariant, so a broken checker cannot pass silently |
| `tests/sim/test_recovery.py` | 22 | Process crash and recovery at 11 points in `worked_example` and in 8 other scenarios; no duplicate replies |
| `tests/sim/test_race_sweep.py` | 5 | The sweep below, plus two mutation checks |
| `tests/sim/test_fuzz.py`, `test_two_chats.py` | 8 | Fuzz smoke; two chats at once share nothing |
| `tests/unit/` | 252 | Reducer, store and `@atomic` AST test, sequencer verdicts, harness (wake clearing, retire racing a wake, kills with no slot leaked, context-limit retirement), rules and validation, `LLMBrain` and `LLMClassifier` against stub clients, tools, market data, scenario schema, CLI |

### Fuzzer

```
$ uv run chorus fuzz --seeds 500 | tail -5
fuzz: 500 seeds, 0 violations
  171202 events, 11462 messages, 6111 requests, 7893 replies
  gate verdicts: dropped=9, ok=7038, stale=27
  1244 corrections, 8002 folds, 131 agent crashes, 1567 retirements, 301 default classifications
```

500 random scenarios (2 to 6 people, 5 to 40 messages, amendments, follow-up chains, cancels,
chatter, router latency up to 400 ms, short keep-alives, agent kills, work-slot caps of 1 to 3),
every invariant checked on every trace. The run took about 6 s of wall time.

### Race sweep

One slow request and one amendment; the amendment's arrival is swept from 200 ms before the
agent's submission to 200 ms after, in 5 ms steps (81 offsets), crossed with three router
latencies: 243 runs. Each run is classified by event order, not by time.

| Router latency | Amendment logged before submit | Logged after submit | Stale verdicts | Violations |
| --- | --- | --- | --- | --- |
| 0 ms | 41 | 40 | 0 | 0 |
| 50 ms | 41 | 40 | 10 | 0 |
| 300 ms | 41 | 40 | 41 | 0 |

In every "before" run the chat got exactly one answer, at the amendment's version, and no
correction. In every "after" run it got the answer at the old stamp followed by exactly one
correction. With zero router latency the gate never fires, because every amendment is classified
before the agent can submit and is folded at a step boundary instead; the gate is exercised only
when classification is slow, which is what the barrier is for.

Two mutation tests confirm the method has teeth: with the stale check removed from the gate, and
separately with the barrier wait removed from `submit`, the checker reports I2.

### The worked example

```
$ uv run chorus sim worked_example
== worked_example: A slow request, a fast one, chatter, a follow-up, a fold-in, a stale answer refused, a late correction.
   103 events, finished: quiescent

-- transcript
   0.000  #1    Alice: @agent summarize this week's BTC funding rates
   1.000  #2      Bob: @agent what's ETH trading at?
   2.000  #3    Carol: lol bob just open the app
   3.000  #4    agent (re #2) [R2 v2 answer]: R2@2: @agent what's ETH trading at?
   4.000  #5    Alice: actually make it the last 30 days
   5.000  #6      Bob: and the same for SOL
   7.000  #7    agent (re #6) [R3 v6 answer]: R3@6: and the same for SOL
  14.000  #8    Carol (re #1): include ETH too
  19.100  #9    agent (re #1) [R1 v8 answer]: R1@8: ...|actually make it the last 30 days|include ETH too
  25.000  #10   Alice: wait, hourly averages not daily
  29.900  #11   agent (re #9) [R1 v10 correction]: R1@10: ...|include ETH too|wait, hourly averages not daily

-- gate verdicts
       t  request  stamp version  verdict
   3.000  R2           2       2  ok
   7.000  R3           6       6  ok
  14.200  R1           5       8  stale
  19.100  R1           8       8  ok
  29.900  R1          10      10  ok
```

The run reports no violations, all 8 assertions passed, first-reply median 2.00 s against a serial
median of 19.10 s (9.55x), 1 stale answer refused, 1 correction, 6 folds. (Two transcript lines
are abbreviated with "..."; the rest is as printed.)

This is the whole contract in one run: R2 is answered at t=3 while R1 is still working (completion
order); m4 is folded in mid-work; m6 is logged at 14.0 but takes 0.2 s to classify, the agent
submits at 14.1 with stamp 5 and barrier 8, the sequencer waits, and at 14.2 the gate refuses
(stamp 5, version 8); the redone answer posts once at 19.1; m7 arrives after the reply and yields
a correction threaded to that answer.

### Concurrent against serial, per scenario

Median time to first reply in the simulator, and the same scenario with one work slot. Scenarios
with a single thread show no difference, as expected.

| Scenario | Requests | Concurrent median | Serial median | Stale refused | Corrections |
| --- | --- | --- | --- | --- | --- |
| worked_example | 3 | 2.00 s | 19.10 s | 1 | 1 |
| burst | 8 | 2.75 s | 13.63 s | 0 | 0 |
| overload (cap 4) | 30 | 6.35 s | 27.80 s | 0 | 0 |
| deadline | 2 | 2.00 s | 21.00 s | 0 | 0 |
| stale_race | 1 | 8.10 s | 8.10 s | 1 | 0 |
| amend_parent_midflight | 2 | 4.25 s | 4.25 s | 0 | 1 |
| late_correction | 1 | 3.00 s | 3.00 s | 0 | 1 |
| chatter_heavy | 4 | 2.25 s | 2.25 s | 0 | 0 |

All 16 scenarios pass with zero violations and all assertions.

### Router evals

From `evals/results.md`, generated from a live run on 2026-12-06 with `claude-haiku-5-5`. I did
not rerun this; it calls the live API.

| Measure | Result | Target |
| --- | --- | --- |
| Accuracy | 65/68 (95.6%) | at least 85% |
| Destructive errors (wrongly applied AMEND or CANCEL) | 0 | at most 2 |
| Settled by rules | 14/68 (20.6%) | |
| Settled by the model | 51/68 | |
| Fell to the default | 3/68 | |
| Median classifier latency | 1.18 s (p95 1.84 s) | |
| Scenario-derived cases | 34/34 | |
| Hand-written cases | 31/34 | |

**This figure is in-sample.** All three permitted prompt revision rounds were used, and the prompt
was tuned on the same cases it is scored on. The first prompt already met the target (58/62,
93.5%, 1 destructive, on the case set as it then stood); the revisions removed specific errors.
Treat 95.6% as an upper bound on what a fresh case set would show. Repeat runs of one prompt
moved by at most one case.

The three misses are all non-destructive. Two are rule errors the model never sees, kept in the
set on purpose as known limits of rule R3: "@agent and the same for ETH" after a long gap with no
reply-to becomes NEW instead of FOLLOW_UP, and the joke "@agent are you even awake lol" becomes
NEW instead of CHATTER. The third, "and for BTC, not ETH", is a genuine ambiguity: the model gave
confidence 0.55 and the default turned an expected AMEND into a FOLLOW_UP.

### Recorded traces

Six traces are committed in `traces/`. The checker passes on each (I5, I9 and I11 skipped for the
live ones); `tests/api/test_traces.py` asserts this on every run.

| Trace | Events | Duration | Shows |
| --- | ---: | ---: | --- |
| `worked_example.mock` | 103 | 29.9 s | One stale verdict, one correction |
| `burst.mock` | 154 | 6.3 s | Eight requests worked concurrently |
| `burst.serial` | 154 | 25.0 s | The same burst with one work slot: a staircase |
| `agent_crash.mock` | 37 | 10.0 s | A kill, a seeded restart, one reply |
| `worked_example.live` | 100 | 55.3 s | Real Claude: a fold from version 1 to 4 mid-work, a gate refusal at stamp 4 against version 8, a correction at stamp 10 |
| `stale_race.live` | 34 | 14.5 s | Real Claude agent, oracle router: a stale verdict at stamp 1 against version 2, then one answer at stamp 2 |

A second live run of `worked_example` lasted 55.2 s and showed the same fold, refusal and
correction, so the shipped `live:` settings were not tuned further.

---

## 10. Build status: what exists, what was cut, stretch items

### The "if time runs short" list

The spec allowed four cuts, in order. I checked the code for each. None was cut.

| Cuttable item | Found | Evidence |
| --- | --- | --- |
| Process recovery | Built | `Supervisor.recover`, `Engine.recover_chats`; `tests/sim/test_recovery.py` (22 tests) crashes and recovers at 11 points in `worked_example` and in 8 other scenarios, asserting zero violations, no duplicate replies, and that t continues from where the first process stopped |
| The `deadline` and `ambiguous_default` scenarios | Built | `scenarios/deadline.yaml`, `scenarios/ambiguous_default.yaml`; both pass in the simulator |
| The events tab | Built | `web/src/components/EventFeed.tsx`: one line per event, classification method tagged, `default` and `heuristic` visibly marked, click-to-seek in replay |
| Context-limit retirement | Built | `agent_loop` retires with reason `context` above `AGENT_CONTEXT_TOKEN_LIMIT`; `tests/unit/test_harness.py::test_context_limit_retires_at_the_next_idle_point` |

### Definition of done

| Item | State |
| --- | --- |
| `make test` and `make e2e` green | Yes (figures in section 9) |
| `make fuzz SEEDS=500` reports zero violations | Yes |
| Every scenario in 10.2 passes in the simulator | Yes, all 16 |
| The six required traces are committed | Yes |
| The checker passes on every committed trace | Yes |
| README results table and `evals/results.md` generated from real runs | Yes (`scripts/results_table.py`; `chorus eval-router`) |
| Demo steps 1 to 4 work with a key in `.env` | Steps 1 to 3 exercised (replay, mock runs through the UI by Playwright, live runs recorded through the same player the server uses); step 4 (free typing, kill) is covered by API tests rather than a scripted browser test |

### Stretch items

None of S1 to S5 was built.

| Item | Status | Note |
| --- | --- | --- |
| S1 Board reuse (`board_search`, `board_get`) | Not built | Needs board access from the tool runner, whose signature is `(name, args, settings)`. Reads cannot affect ordering, so no invariant would change. |
| S2 Committing tools | Not built | There are no tools with side effects. This is the item with real design content: it needs a commit protocol and a new invariant. |
| S3 Clarifying questions | Not built | The low-confidence path applies the non-destructive default at once and tells the agent to state its reading. |
| S4 Sub-agents | Not built | |
| S5 Merge | Not built | A wrongly created follow-up stays a separate request. |

---

## 11. Known limits

**The router is serial per chat.** One worker classifies one message at a time, in seq order. A
chat that outpaces the classifier delays replies through the barrier: every submission waits until
the router has passed the messages that arrived before it. With a median classifier latency of
about 1.2 s, a sustained rate above roughly one unruled message per second per chat builds a
routing backlog, and replies wait behind it. Rules settle about a fifth of messages with no model
call. The delay is bounded by `ROUTER_TIMEOUT_S` (8 s) per message, after which the default
applies. This is the price of a total order on classification, and it is what makes I2 hold.

**One process.** All chats share one event loop and one SQLite file. A slow synchronous section
anywhere delays everything. There is no failover; recovery is a restart with a fold of the log.

**Mock market data.** The tools return deterministic synthetic values. Nothing about tool
failure modes, rate limits or data freshness of a real provider is exercised.

**Requests in one thread are not parallel.** A chain of five follow-ups is worked one at a time,
and an amendment to an early request preempts the later ones. A long thread is a small serial
system.

Further limits found in the code or the evals:

- **Rule R3 over-triggers.** Any `@agent` message from someone with nothing recent becomes a new
  request, so a joke addressed to the agent gets an answer, and a late "@agent and the same for
  ETH" with no reply-to becomes a new thread instead of a follow-up. Both are non-destructive.
- **A misrouted message has no undo.** A wrong FOLLOW_UP costs an extra reply and a wrong NEW an
  extra thread; there is no merge (S5) and no clarifying question (S3).
- **The eval figure is in-sample** (section 9).
- **The router model must accept forced tool use** (section 7). The failure mode is safe but
  degraded.
- **A deadline does not cancel work in progress.** The failure reply is posted on time; the tool
  call runs to completion and the agent notices at its next step boundary.
- **An exception inside an atomic block does not roll back.** `store.batch()` commits whatever
  was emitted before the exception. Memory and the log stay equal, which is the property recovery
  needs, but a half-applied block is possible in principle (for example a message marked classified
  whose request was never created). No test injects a fault inside an atomic block.
- **Context grows with the thread.** One conversation per thread means a long-lived thread
  accumulates tokens until context retirement replaces the agent with one seeded from the board,
  which carries answers and turns but not tool results.
- **Model-call permits are global** (`MAX_CONCURRENT_LLM`, default 4). A busy chat can slow
  another chat's agents. It cannot affect their ordering.
- **`VirtualTimeLoop` relies on asyncio internals.** Pinned by a test for CPython 3.11 to 3.13.
- **Live behaviour is sampled, not proven.** I5, I9 and I11 are mock-only. Live runs are held to
  the other invariants, but the model's adherence to "Updated:", crediting and addressing is
  prompt-driven and was observed in one scripted run, not checked mechanically.

---

## 12. Scaling path

The design scales by partition, because every guarantee is per chat and chats share nothing but
the model-call permits.

1. **Partition chats across workers by `chat_id`.** Each worker runs the same engine for its
   chats. A chat lives on exactly one worker at a time, so the single-writer argument in section 3
   holds unchanged inside each partition. Routing a message to its worker is a hash lookup.
2. **Move the event log to a per-chat ordered stream.** Replace the SQLite table with a durable
   log partitioned by chat (one ordered stream per chat, appended by its owner). `emit` already
   has the right shape: apply, append, fan out. Rebuild and recovery are a fold of the chat's
   stream, as now. Moving a chat between workers is: stop, fold the stream on the new worker,
   run the existing `recover` path.
3. **Keep one sequencer per chat as its only writer.** The gate's correctness rests on the check
   and the post being one step by one writer. That must survive any redesign: agents may move to
   other processes and submit over the network, but the barrier snapshot, the wait for
   `routed_seq`, and gate-and-post stay with the chat's single owner. In a multi-process form the
   atomic block becomes a conditional append ("post if version is still v") on the chat's stream.

What would change first under load, in order: the global model permits become per-worker budgets;
the per-chat router becomes the bottleneck for very busy chats, where the options are a cheaper
first-pass classifier or more rules, not parallel classification (which would break the seq-order
argument the barrier depends on); and agents, which are already isolated behind the board and the
submit call, are the natural unit to move out of process.

What would not change: the event schema, the reducer, the invariants, and the checker. A trace
from a distributed deployment would be checked by the same function.
