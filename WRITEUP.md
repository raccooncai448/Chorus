# Chorus: design writeup

## 1. The brief, and what it is taken to mean

> In a busy group chat, people send our agent several requests at once, and answering them
> serially builds a backlog. Build a system that works on many requests concurrently while each
> chat still gets a coherent, ordered stream of answers, including when a request is amended or
> extended mid-flight. The architecture is yours. On the nature of the swarm is useful background.

Concurrency by itself is easy: start a task per message. The hard part is the second half of the
sentence. These are the readings this design commits to.

**Ordered** does not mean "answers appear in the order the questions were asked". That would bring
back head-of-line blocking: a quick price check would wait behind a slow backtest. It means:

- Every reply is attached to the message it answers (a reply-to link), so a reader can always tell
  which answer belongs to which question, whatever order they land in.
- Unrelated requests are answered as they finish.
- Related requests are answered in causal order. A follow-up ("and the same for SOL") is never
  posted before the request it leans on has been settled.
- Per request, replies only move forward: one answer, then at most corrections, each written
  against a strictly newer version of the request.

**Coherent** means the chat never sees an answer to a question nobody is asking any more:

- No stale answers. An answer is posted only if it was written against the current version of
  its request, and only after every message that arrived before it was submitted has been taken
  into account.
- One outcome per request version. No duplicates, nothing after a cancel.
- Chatter gets no reply. People talking to each other are left alone.

**Amended** means a message changes what the right answer to an existing request is ("actually
make it 30 days"). **Extended** means a message asks for one more thing that leans on an existing
request ("and the same for SOL"). The two are handled differently, and a third case, **cancel**,
falls out of the same machinery.

These readings are written down as checkable invariants (section 7). Everything else in the
system exists to keep them while work runs in parallel.

## 2. The design

```
 people's messages
        |
     ingest          next seq number, logged at once
        |
     router          one per chat, in seq order: NEW / AMEND / FOLLOW_UP / CANCEL / CHATTER
        v
  +-----------+-----------+
  | agent A1  | agent A2  | ...   one agent per thread, threads concurrent,
  | thread 1  | thread 2  |       requests inside a thread serial
  +-----------+-----------+
        |  submit(request, text, stamp)
        v
    sequencer        barrier, then the gate: ok / stale / dropped / dep_unsettled / duplicate
        v
   the chat                       supervisor: spawn, retire, restart, deadlines
```

It is a single asyncio process. The parts, and why each is there:

**Event log** (`store.py`, `state.py`, `events.py`). Every state change is one event appended to
one SQLite table. The in-memory state (messages, requests, threads, agents: "the board") is a
pure fold of the log through one reducer. This buys three things. A crashed process or agent can
be rebuilt from the log. A recorded run is a complete account of what happened, so a checker can
read a trace and decide whether the contract held. And there is exactly one place where state
changes, so there is no second copy to drift. Multi-event changes that must not be interleaved
are wrapped in `@atomic`: a synchronous block (it is a decoration-time error to make one
`async`) whose events commit as one transaction. On a single event loop, a synchronous block is
a critical section for free.

**Ingest** (`ingest.py`). Gives each inbound message the next sequence number in its chat and
logs it immediately, before any classification. The seq is the chat's clock. Everything later is
defined against it.

**Router** (`router/`). One worker per chat. It decides what each message means for the board and
applies that decision, strictly in seq order, one at a time. The kinds:

| Kind | Meaning | Effect on the board |
| --- | --- | --- |
| NEW | An independent request | New request, new thread, new agent |
| AMEND | Changes what the right answer to an existing request is | Adds a turn to the request and bumps its version; in-flight follow-ups that depend on it are bumped too |
| FOLLOW_UP | A further deliverable that leans on an existing request | New request in the same thread, depending on the target; same agent |
| CANCEL | The requester withdraws a request | Request ends; "Cancelled." is posted under the cancelling message |
| CHATTER | Not for the assistant | Nothing |

Serial application is deliberate. The meaning of "actually make it 30 days" depends on what came
before it, so messages have to be interpreted in order even though the work they create runs in
parallel. The router is therefore the one serial stage, and section 5 covers how its cost is
kept down.

**Agents** (`agents/harness.py`). A thread is a root request plus its follow-ups, and one agent
serves it. Threads are the unit of concurrency: different threads run side by side, while
requests inside a thread are worked one after another by an agent that keeps the conversation's
context. This matches how the work is actually coupled. "The same for SOL" needs what the agent
just did for ETH; an unrelated price check does not. The harness is deterministic code around a
"brain" (a scripted one in tests, Claude Sonnet 5.5 in live chats): it reads the board, feeds the
brain new turns, runs its tool calls, and submits its answer with a stamp.

**Sequencer** (`sequencer.py`). The only component that posts to the chat. Agents never post;
they submit. This is the centre of the design and is described in the next section.

**Supervisor** (`supervisor.py`). Spawns an agent when a thread gets work, retires it after 120 s
idle or when its context grows past a limit, and restarts the thread's work with a fresh agent if
one crashes (twice per request, then the request fails with a visible failure reply). It also
fails a request that has made no progress for the deadline (one hour since its last change) and
restarts the router worker if it ever dies. A work-slot limit caps how many threads per chat are
worked at once (8 by default); the rest wait in arrival order.

### Versions, stamps and the gate

A request's **version** is the seq of the latest message that created or amended it. When an
agent reads a request's turns it records the version it has seen. When it submits an answer, the
submission carries that number as its **stamp**.

The sequencer then does two things.

1. **Barrier.** At the moment of submission it notes the seq of the latest inbound message in
   the chat, and waits until the router has applied everything up to that seq. Without this, an
   amendment that had arrived but was still being classified would be invisible to the gate, and
   a stale answer would slip through.
2. **Gate.** In one atomic block it compares stamp to version and posts or refuses.

| Verdict | Condition | What happens |
| --- | --- | --- |
| `ok` | Stamp equals the current version | Posted: an answer (reply to the request's message) or, if one was already posted, a correction (reply to the previous answer) |
| `stale` | The request was amended after the agent last read it | Refused. The agent is told, reads the new turns and submits again |
| `dropped` | The request was cancelled or failed | Refused. The agent moves on |
| `dep_unsettled` | The request it depends on has no current answer yet | Refused. The agent goes back to the earlier request first |
| `duplicate` | This version was already answered | Nothing posted |

This is optimistic concurrency control: nobody locks a request while it is worked on, anyone can
change it at any time, and the conflict is caught at the one point where it would become visible.
The alternative, killing and restarting the agent on every amendment, throws away work that is
usually still useful ("make it 30 days" after the agent has already found the data source). Here
the agent keeps its context and is simply told what changed.

An amendment that arrives *after* its request was answered cannot be caught by any gate. It bumps
the version, the request becomes unsettled again, the agent is woken (or a new one is started),
and the new answer is posted as a correction under the old one.

### A walk through one amended request

This is `scenarios/worked_example.yaml`; `make sim SCENARIO=worked_example` prints it. Times are
simulator seconds, `#n` is a seq.

| t | Event |
| --- | --- |
| 0.0 | `#1` Alice: "@agent summarize this week's BTC price action". NEW: request R1, version 1, agent A1 starts. |
| 1.0 | `#2` Bob: "@agent what's ETH trading at?". NEW: R2, its own thread and agent, working alongside R1. |
| 2.0 | `#3` Carol: "lol bob just open the app". CHATTER. |
| 3.0 | R2 answered under `#2`. It did not wait for R1. |
| 4.0 | `#5` Alice: "actually make it the last 30 days". AMEND R1, version 5. A1 is mid-work; at its next step it sees the version moved and reads the new turn. Nothing has been posted, so nothing needs retracting. |
| 5.0 | `#6` Bob: "and the same for SOL". FOLLOW_UP to R2: R3, in R2's thread, handled by the agent that just answered R2. Answered at 7.0. |
| 14.0 | `#8` Carol, replying to `#1`: "include ETH too". AMEND R1, version 8. |
| 14.2 | A1, which was already drafting, submits with stamp 5. The gate sees version 8: `stale`, refused. A1 reads Carol's turn and reworks. |
| 19.1 | A1 submits with stamp 8: `ok`. One answer for R1, covering 30 days and ETH, posted under `#1`. |
| 25.0 | `#10` Alice: "wait, hourly not daily". AMEND R1, version 10, after the answer. |
| 29.9 | Correction posted under the answer, stamped 10. |

The chat saw four replies for three requests, each attached to what it answers, none of them
out of date at the moment it appeared. With one work slot the same script has a median first
reply of 19.1 s; with concurrency it is 2.0 s.

## 3. Amend, extend, cancel: stage by stage

| Stage | Amend | Extend (follow-up) | Cancel |
| --- | --- | --- | --- |
| Router | Adds a turn, version becomes the message's seq. In-flight requests that depend on it get a "the request this depends on changed" turn and a new version too. Wakes the thread's agent, or starts one if it has retired. | Creates a request in the target's thread with `depends_on` set. Wakes or starts the agent. | Only from the requester (anything else is downgraded to chatter). Marks the request cancelled, posts "Cancelled." under the cancelling message, wakes the agent. |
| Agent, between steps | After every model call the harness re-reads the board. If the version moved: a drafted answer is not submitted, the new turns are added to the conversation, work continues. | Nothing changes for the current request. The follow-up is picked up when the current one is done. | The harness stops working on the request and notes in the conversation that it ended. |
| Agent, tools running (live) | The tools are stopped at once; see below. | Tools keep running. | The tools are stopped at once. |
| Gate | A submission stamped with the old version is `stale`. | The follow-up's answer is `dep_unsettled` until the request it leans on has a current answer. | Any late submission is `dropped`. |
| After an answer | A correction, as a reply to the answer. | A new answer under the follow-up message. | Cancel after the answer: acknowledged, nothing else posted. |

If an earlier request in a thread is amended while the agent is on a later one, the agent drops
back to the earlier request first, since the later one depends on it.

### Tool preemption

Checking only between steps is enough for correctness, but not for responsiveness once tools are
real: a tool can run for up to an hour, and an amendment that lands one second into it would
wait. So in live chats (`PREEMPT_TOOLS`), while a step's tools run, the harness also waits on its
wake signal. If the request was amended or ended, or an earlier request in the thread changed,
the tool tasks are cancelled, which kills the sandbox process. The agent's open tool calls are
closed with a note saying how long they ran and why they were stopped, the new turns are added,
and the agent's next model call decides what to do with the change. A follow-up does not preempt,
because it does not change the work in hand.

Model calls are not interrupted. A change that lands during one is seen when it returns. That
bounds the delay to one model call rather than one tool run, and avoids paying for a call whose
output is thrown away mid-stream.

Preemption changes when the agent hears about a change. It does not change who decides whether
an answer is posted. That is still the gate.

## 4. How routing decides

Routing is where natural language meets the board, and it is the least certain part of the
system (section 8).

**Rules first, and only two.** An explicit cancel from the requester is settled without a model:
a reply to the request containing a cancel phrase, or a "never mind" that is addressed to Chorus
or is little more than the phrase itself when the sender has exactly one request in flight. And
the first addressed message in a chat with no requests is NEW, since there is nothing it could
continue.

The original design had two more rules: "no @mention means chatter" and "addressed, with nothing
recent to amend, means NEW". Both were removed. People stop typing the mention once a
conversation is going, and an addressed top-level message may be picking an old thread back up.
Only a reader of the text can tell. The cost is that nearly every message in a live chat is now a
model call.

**Then the classifier** (Claude Haiku 5.5, one forced tool call, thinking off). It is given the
message, the last six messages, and the candidate requests: everything still in flight or
recently changed, plus the latest request of *every* thread however old, each with the start of
the answer Chorus gave. That last part is what lets a top-level "expand on the hedging advice
you gave me earlier" become a FOLLOW_UP in the old thread, handled by that thread's agent (or a
fresh one briefed from the board), with the reply posted under the new message. It returns a
kind, a target and a confidence. It no longer writes a reason: that sentence was most of the
output time.

**Then validation, always.** A target must be a real candidate. A CANCEL not from the requester
becomes chatter. A reply written inside a thread is never treated as an unrelated new request; it
becomes a follow-up in that thread.

**The non-destructive default.** AMEND rewrites the answer someone is waiting for and CANCEL
throws a request away; NEW and FOLLOW_UP only add work. So when confidence is below 0.6, the call
fails or times out (8 s), or the output is malformed, the router falls back to a reading that
never amends or cancels. If the model named a target but was unsure, the default is a follow-up
to that target. A reply defaults to a follow-up in its thread, an addressed message to NEW, and
an unaddressed message from someone with nothing in flight to chatter. The error budget is spent
on "one extra reply", not on "silently changed someone's answer".

### Batch classification

With one model call per message at 0.7 to 0.9 s each, the serial router becomes the bottleneck in
a burst: 50 simultaneous requests took 42.9 s just to route, and agents could not start until
their message was reached.

In live chats, when several messages are already waiting (up to `ROUTER_BATCH`, 10), they are
classified in one call. The model labels them in order, each as if the earlier ones had been
applied as it labelled them, and a later message may target the request an earlier one in the
batch will create. What does not change is the application: decisions are still applied one at a
time in seq order, each through the rules and validation against the board as it then is. If one
is applied differently from what the model proposed (a rule fired, validation changed it), the
later labels were built on a wrong premise, so the rest of the batch is classified again. A
failed or malformed batch falls back to one message at a time. The same 50-message burst routed
in 11.7 s.

Batching only looks at what has already arrived. It never waits to fill a batch, so a lone
message pays no extra latency.

## 5. The swarm layer

The brief points to "On the nature of the swarm" as background. The part of that idea this system
takes on is modest and specific: many workers, no worker in charge of the others, coordination
through a shared medium rather than through messages between workers.

- **The board is the shared medium.** Agents do not talk to each other. `board_search` and
  `board_get` let any agent read any request in the chat: its turns and its latest posted answer.
  "Compare what you found for Alice with what you found for Bob" is answered by a third agent
  reading two rows, not by three agents negotiating.
- **A shared toolbox that agents build themselves.** There are no preset market-data tools. Each
  chat starts with an empty toolbox. An agent that needs price history writes a Python tool with
  `create_tool`; from then on every agent in the chat is offered it by name. Work done by one
  agent leaves something behind that changes what the next one does. Reset wipes it.
- **Delegation.** `delegate` runs one-shot sub-agents, several in parallel within a step. They
  share the toolbox and the board, see nothing of the parent's conversation, cannot delegate
  further and can never post.

The built-in tools are exactly `submit_answer`, `board_search`, `board_get`, `delegate`,
`create_tool` and `list_tools`.

**Running model-written code.** Tool code is checked when it is created (AST checks, an import
allowlist, no underscore attributes, a size cap) and run in a fresh subprocess per call with an
empty environment and time, CPU and memory limits. On macOS that process is wrapped in
`sandbox-exec` with a deny-by-default profile: no network, no file writes, reads only inside the
Python installation and system libraries. The only way out is `market(path, params)`, an RPC over
the pipe to the parent, which calls the Massive market-data API (formerly Polygon.io). The key,
the rate limiter and the cache stay in the parent.

**What this is not.** It is not an emergent or self-organising system in any strong sense. The
order of the chat is not something agents arrive at; it is imposed by two deliberately central,
deterministic components, the router and the sequencer. That is a choice. The brief asks for a
guarantee, and a guarantee is easier to state and check when one small piece of non-model code
holds it. The swarm supplies throughput and shared capability. It is not trusted with ordering.

**Scope.** Real market data, self-written tools and the simulated co-workers (four personas
driven by one Haiku loop per chat, whose messages go through the router like anyone's) go beyond
the brief. They are the demo environment: they make tools slow enough, and the chat busy enough,
that concurrency and mid-flight changes are visible. The ordering contract is the deliverable.

## 6. The web app and the scripted traces

The app is a Slack-style channel at `/`: threads in a side pane with "also send to channel", an
@mention menu, typing indicators and Reset. An Activity panel shows one box per thread agent
(current request, queue, done, tools) and the shared Toolbox with each tool's code; a Lanes tab
shows one live bar per agent.

"Play trace" runs a scripted set of messages on a schedule into a fresh live chat with input
locked. Traces are how the live behaviour was exercised repeatably:

| Trace | Exercises |
| --- | --- |
| `test_basic_preemption` | A long job redirected ten seconds in |
| `test_tool_preemption` | A one-minute tool stopped mid-run by the requester |
| `test_parallel` | 50 requests from 10 senders within a second |
| `test_agent_communication` | A third person asks for two unrelated threads to be compared |
| `test_non_thread` | A top-level message that picks an old thread back up |

## 7. Verification: proven, tested, demonstrated

The contract is thirteen properties checked by `sim/invariants.py`, a pure function over an event
trace that rebuilds state with the same reducer the engine uses.

| | Property |
| --- | --- |
| I1 | Attribution: every reply names its request and replies to the right message (answer to the request, correction to the previous answer, cancel ack to the cancelling message) |
| I2 | No stale replies: a posted answer's stamp equals the request's version, and every message up to its barrier was classified first |
| I3 | One outcome: one reply per (request, version), one answer per request, stamps strictly increase, everything settled at the end |
| I4 | Causal order: a follow-up is posted only when what it depends on is settled |
| I5 | No head-of-line blocking: an undisturbed request that got a slot at once is answered within its own work time |
| I6 | Every message classified exactly once; chatter creates nothing and gets no reply |
| I7 | Cancelled and failed are final; nothing is posted afterwards |
| I8 | Log integrity: seqs gapless, event ids and time monotonic |
| I9 | Content matches stamp: the text is what that version of the request asked for (scripted agents) |
| I10 | At most one live agent per thread |
| I11 | No unexpected failures |
| I12 | The work-slot cap is respected |
| L1 | Liveness: the run reaches quiescence |

There are three levels of evidence, and they should not be confused.

### Proven, for what the simulator runs

The simulator runs the real engine (the same ingest, router worker, harness, sequencer and
supervisor code) on a virtual clock, with an oracle classifier that returns each message's label
from the scenario and scripted agents with fixed step times. Runs are deterministic. On every
trace the checker either passes all thirteen properties or names the event that broke one.

- 16 scenarios, each also with its own assertions (`make quick` runs them with the unit tests:
  456 tests in about 3 s).
- A race sweep: one amendment moved across the agent's submission from 200 ms before to 200 ms
  after in 5 ms steps, at three router latencies (243 runs). Two companion tests remove the
  version check and the barrier in turn and confirm the sweep then fails, so the checker is
  known to be able to see the bug it guards against.
- A fuzzer that generates random scenarios with amendments, cancels, follow-ups, chatter and
  agent kills (`make fuzz`), and negative tests that feed the checker hand-broken traces.
- Recovery: a run stopped at arbitrary points and restarted from the SQLite file still passes.

"Proven" here means checked exhaustively over those traces, not a formal proof. And it covers
exactly this configuration: step-boundary change handling, scripted agents, perfect routing.

### Tested, but outside the invariant checker

The following are **not** exercised by the simulator or the checker: tool preemption, batch
classification, the toolbox and sandbox, delegation, board reads, and the co-workers. They are
off or absent in simulator runs. Their evidence is unit tests with stubbed model clients (for
example: an amendment stops a running tool and is folded at once, a cancel stops it, a follow-up
does not; a batch is applied in order, a rule outranks a batch label, a diverging decision
triggers reclassification, a failed batch falls back) and, for the sandbox, tests that run real
child processes.

The reason to expect the ordering guarantees to hold for them anyway is structural. None of these
features touches the path a reply takes. Preemption changes when a tool stops and when the agent
reads a change. Batching changes how many model calls produce the router's proposals, not the
order or the checks under which they are applied. Tools, delegation and board reads only change
what text the agent ends up submitting. Every reply still goes through `Sequencer.submit`: the
barrier, then the version check, in one atomic block. That is an argument, not a measurement,
and the obvious next step is to close the gap (section 9).

### Demonstrated live

From live runs on 2026-12-07:

| Run | Observed |
| --- | --- |
| `test_parallel`, batch classification | 50 requests routed in 11.7 s, 50 agents, 50 timers running at once, first answer 17.2 s, last 34.8 s, no failures |
| `test_parallel`, one at a time | 42.9 s to route, first answer 42.9 s, last 63.6 s, at most 21 timers at once |
| `test_tool_preemption` | A 60 s wait stopped 11 to 12 s in; Chorus answered that about 48 s remained |
| Amend during a deliberately slow tool | Stopped the instant the amendment was classified, re-run 1.6 s later, answer about 5 s after the amendment |
| Amend while working | One answer with the change folded in, no stale answer |
| Follow-up while working | Queued on the same agent |
| Amend after the answer | A correction |
| Cancel | "Cancelled." and no answer |

Classifier latency was about 0.7 to 0.9 s per single message (median 0.73 s over 49 calls) and
1.5 to 2.5 s per batch of ten. These are single runs, not distributions.

The router evaluation (`evals/results.md`) scores 66 of 68 with no destructive errors. It is 68
single-message cases, half of them derived from the scenarios the prompt's examples come from, so
it is partly in-sample, and it does not exercise batching.

## 8. Judgment calls and trade-offs

| Decision | Instead of | Why | Cost |
| --- | --- | --- | --- |
| Thread as the unit of concurrency | A task per message, or one agent for the chat | Follow-ups need the context of what they follow; unrelated requests do not | A long request blocks its own follow-ups |
| Version stamp checked at a gate | Locking a request, or restarting the agent on every change | Changes are accepted at any time; work done so far is kept | An occasional answer is drafted and refused |
| Correct after the fact | Holding answers back in case of an amendment | An amendment can arrive at any time; waiting has no principled bound | The chat can briefly show an answer that is then corrected |
| Serial router per chat | Classifying messages in parallel | A message's meaning depends on the ones before it | The router is the bottleneck in a burst; batching addresses most of it |
| Batch only what is already waiting | A fixed batching window | No added latency for a lone message | Batch size depends on arrival timing, so runs are less repeatable |
| Classifier for almost everything | The mention and recency rules | The rules were wrong in ordinary use (dropped mentions, revived threads) | A model call per message; routing quality is the model's |
| Non-destructive default | Trusting low-confidence labels | A wrong follow-up costs a reply; a wrong amend corrupts an answer | Some true amendments become follow-ups |
| Only the requester can cancel; anyone can amend by replying or naming the request | Symmetric permissions | Losing someone's request is worse than changing it visibly | A third party cannot stop a runaway request |
| Preempt tools, not model calls | Cancelling everything | Bounded delay without discarding paid output | Up to one model call of lag |
| Agents write their own tools | A fixed tool set | Shows shared capability accumulating across agents; no tool list to maintain | Runs model-written code; first use of anything is slower |
| One sequencer, deterministic code | Letting agents coordinate posting | The guarantee lives in a few dozen lines that can be checked | A central component per chat |

## 9. Limits and what to do next

**The checker does not cover the live-only features.** Section 7 says this at length. The fix is
mechanical: turn `PREEMPT_TOOLS` on in a set of simulator scenarios with scripted long tools, add
a scripted batch classifier, and let the fuzzer vary both. The invariants themselves would not
need to change.

**Routing is the soft spot.** It is a prompt plus two rules. Misroutes found in live use during
development were fixed by editing the prompt and the rules, which is not a method that
converges. The evaluation set is small and partly in-sample. A misrouted message has no undo: a
wrong FOLLOW_UP costs an extra reply, but a wrong AMEND changes someone's answer, and nothing
in the chat lets a person say "that was not for you". Next: a held-out evaluation set drawn from
real transcripts, cases for batches, and a visible routing note on low-confidence decisions with
a way to reverse them.

**Old threads stay reachable only up to a cap.** The classifier is shown at most 24 candidate
requests (recent ones plus each thread's latest). In a chat with more threads than that, the
oldest drop out of view and a message picking one up again would be treated as new.

**The sandbox is strong only on macOS.** Elsewhere the kernel-level layer is missing and
agent-written code runs in a plain subprocess with the AST check, restricted builtins, an empty
environment and resource limits. Code that defeated those could read files and open sockets as
the server's user. Running model-written code at all is a deliberate choice for a demo; a
deployment would put it in a container or microVM.

**Preemption stops tools, not model calls**, so a change can wait for one model call.

**Retired agents lose their private context.** An agent retires after 120 s idle. A later
follow-up gets a fresh agent briefed from the board: the asks and the last posted answers only.
Intermediate findings and tool results are gone, so "expand on that" may redo work. Tools it
wrote survive in the toolbox.

**No undo of posted text.** A correction is a new message under the old answer. The old answer
stays visible.

**Single process.** One event loop, one SQLite file, the board in memory and rebuilt from the log
on restart. Per chat, at most 8 threads are worked at once and 4 agent model calls run at a time
by default (`test_parallel` raises both). What breaks first with scale is the single SQLite
writer and the memory held by full chat state, then model rate limits. The split is already
drawn: the router is per chat and shares nothing across chats; so is the sequencer; agents only
touch the system through reading the board and calling submit, so they are the natural unit to
move to other processes. The one thing that would have to change is the gate: today it is atomic
because it is a synchronous block on one loop, and across processes it becomes a compare-and-set
on the request's version in the store.

**Market data.** US stocks and ETFs are real time. Crypto is end-of-day only and limited to 5
requests a minute, and the provider has no funding rates or open interest, so some natural
questions for a trading chat get an honest "not available".

**Costs.** Every message not settled by a rule is a Haiku call. Co-workers at High post on their
own until 40 messages have passed without one from a real person. `test_parallel` is 50 Sonnet
agents. There is no per-chat budget.
