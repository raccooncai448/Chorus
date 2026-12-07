

# Build spec: concurrent group chat agent
[date value='2026-12-06'/] · [mention user='u_msveogPuvdPGK0pdVoRk0w' name='Daniel' self='true'/]

## 1. Purpose, deliverables and scope
Build Chorus: a system that lets one AI agent serve a busy group chat by working on many requests at once, while each chat still receives a coherent, ordered stream of answers, including when a request is amended or extended mid-flight.
This spec is written for a coding agent to implement end to end, with no access to its author. Where it says 'decision', the choice is made; do not reopen it. Where something is unspecified, pick the simplest option that keeps the contract in section 2 true, and record the choice in WRITEUP.md.

### The brief (verbatim)
> In a busy group chat, people send our agent several requests at once, and answering them serially builds a backlog. Build a system that works on many requests concurrently while each chat still gets a coherent, ordered stream of answers, including when a request is amended or extended mid-flight. The architecture is yours. On the nature of the swarm is useful background.

### Deliverables
- A Python backend that implements the pipeline: event store, router, per-thread agents, sequencer, supervisor.
- A deterministic simulator with an invariant checker and a fuzzer. This is the proof that the contract holds.
- A web app for the demo: a group chat on the left, a live view of the system's internals on the right, and a transport bar that replays recorded runs or drives live ones.
- A scenario library (YAML) used by tests, the simulator, the demo and the router evals.
- Recorded traces committed to the repo, so the demo works with no network.
- README.md (how to run, results) and WRITEUP.md (design, judgment calls, limits).

### Assumptions to state in the writeup
- A chat is one shared channel. Several people and the agent see every message.
- The system serves many chats. Ordering guarantees are per chat, not per user and not global.
- The demo domain is a crypto trading group chat. Market data comes from a deterministic mock provider, so runs are reproducible and need no third-party API.

### Out of scope (name these in the writeup, do not build)
- Distributed deployment, message brokers, multiple processes. Scaling is described, not built.
- Real chat platform adapters (Slack, Telegram). The web app is the chat.
- Token-by-token streaming of answers into the chat. Replies are posted whole.
- Peer-to-peer messaging between agents.
- Authentication and multi-tenant security.

### Priorities
- P0: sections 2 to 5 with mock brains, the simulator, the invariant checker, and the worked_example scenario passing.
- P1: the web app, real Claude router and agents, replays, the full scenario library, fuzzing, router evals, crash handling.
- Stretch: items S1 to S5 in section 12. Build only after the definition of done in section 11 is met.

### Three modes, one engine
| Mode | Clock | Router | Agent brain | Used for |
| Simulator | Virtual (jumps, never waits) | Oracle from scenario labels | Scripted MockBrain | Tests, fuzzing, invariant proof |
| Server, mock | Real | Oracle, or a heuristic for typed messages | Scripted MockBrain | Demo with no key or network |
| Server, live | Real | Rules, then Claude | Claude with tools | The real thing |
The engine code (ingest, router apply, harness, sequencer, supervisor) is identical in all three. Only the clock, the classifier and the brain are swapped.

## 2. The contract
Every run, in every mode, must satisfy the invariants below. The invariant checker (section 8.2) asserts each one over the recorded event trace. Write the checker before the components.

### Definitions
- Inbound message: a chat message from a person. Reply: a chat message from the agent.
- seq: the per-chat sequence number given to every chat message, inbound or reply, in arrival order, starting at 1.
- Request: one unit of asked-for work, with one version and one final outcome.
- Version of a request: the seq of the latest inbound message that created or amended it. Versions are therefore increasing but not consecutive.
- Stamp of an answer: the request version the agent had folded in when it produced the answer. The harness sets the stamp; the model never does.
- Reply kinds: answer (first answer to a request), correction (a later replacement answer), cancel_ack, failure.
- Settled: a request that is cancelled or failed, or whose latest answer or correction has stamp equal to its version.
- Barrier of a submission: the seq of the latest inbound message in the chat at the moment the agent submits.

### What 'ordered' and 'coherent' mean here
Ordered means all four of:
- Independent requests are answered in completion order, not arrival order. That is the point of concurrency.
- Within a dependency chain, replies come in causal order (I4).
- Per request, the answer comes before any correction, and posted stamps strictly increase.
- No reply reflects an older version of a request than the one current when it was submitted (I2).
Coherent means: every reply is threaded to the request it answers and names its addressee; a correction is a complete replacement answer that begins 'Updated:' and says what changed; a message never gets two competing answers.
'Amended' and 'extended' in the brief map to: a change or added scope on the same deliverable is an AMEND (same request, new version). A new deliverable that leans on an earlier one is a FOLLOW_UP (new request, same thread).

### Invariants
I2, I3's uniqueness rules, I4 and I9 apply to kinds answer and correction only.
| Id | Invariant | Checkable statement |
| I1 | Attribution | Every reply carries a request_id. An answer's reply_to is the request's originating message. A correction's reply_to is the previous answer or correction for that request. A cancel ack's reply_to is the cancelling message. A failure's reply_to is the originating message. |
| I2 | No stale replies | For every posted answer or correction with stamp v for request R: v equals R.version at the reply_posted event, and every inbound message with seq at most the submission's barrier has a message_classified event earlier in the trace. |
| I3 | One outcome, monotonic | At quiescence every request is settled. At most one reply per (request_id, stamp). At most one reply of kind answer per request. Stamps posted for a request strictly increase. |
| I4 | Causal order | If R depends on D, then at the event where R's answer or correction is posted, D is settled. |
| I5 | No head-of-line blocking | Mock mode only. For a request that is a thread root, was never amended, bumped, cancelled or restarted, and started within 0.05 s of being created (so it never waited for a work slot): time from request_created to its reply_posted is at most its scripted work time, plus the barrier wait (answer_submitted.t to gate_verdict.t), plus 0.25 s. |
| I6 | Every message routed once | Every inbound message has exactly one message_classified event. A message classified CHATTER creates no request and causes no reply. |
| I7 | Terminal states are final | A request's status changes at most once, from active to cancelled or failed. At most one cancel_ack or failure reply per request. No answer or correction is posted for it afterwards. |
| I8 | Log integrity | Per chat: seq values strictly increase with no gaps; event ids strictly increase; t never decreases. |
| I9 | Content matches stamp | Mock mode only. An answer or correction's text equals the canonical rendering of that request's turns with seq at most its stamp (section 6.4). |
| I10 | One agent per thread | At every event, each thread has at most one live agent. |
| I11 | No unexpected failures | Mock mode only. No request_failed event unless the scenario declares it in expect_failures. |
| I12 | Cap respected | At every event, the number of agents in a chat with phase thinking, tool or submitting is at most MAX_ACTIVE_THREADS_PER_CHAT. At quiescence every live agent is idle. |
| L1 | Liveness | Simulator only. The run reaches quiescence (section 8.1) before its time cap. |

### Decisions
- How 'superseded' is defined. A reply is stale if a message that arrived before the agent submitted would have changed it. A message that arrives after submission produces a correction. The barrier in I2 makes this precise and bounded.
- Versions are logical. The version is the seq of the latest creating or amending message. Wall-clock time is recorded for display and latency metrics and is never compared for correctness. When two things happen at the same instant, event id order decides.
- Failures must be loud. A deadline that quietly fails a stuck request would hide bugs, so I11 and L1 treat any undeclared failure or non-terminating run as a violation.

## 3. Architecture overview
One process, one asyncio event loop. Every state change goes through one function, store.emit(event), which applies the event to in-memory state with a pure reducer, persists it to SQLite, and fans it out to subscribers (the WebSocket feed, the trace recorder).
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

### Concurrency discipline (the rule that makes the design correct)
- Python runs one coroutine at a time. A block of code with no await in it is atomic.
- Every state change is a synchronous call to store.emit(...). No component mutates state directly.
- The router's 'apply a classification' step, the sequencer's 'check the gate and post' step, the agent's retire check, and the supervisor's exit handling are each one synchronous block.
- Anything slow (model calls, tool calls, sleeps) happens outside those blocks.
Implementation rules:
- Mark each such function @atomic. The decorator raises at decoration time if inspect.iscoroutinefunction(fn), and runs the function inside store.batch().
- Inside store.batch(), each emit applies to memory at once (so later lines in the block see the new state), the SQLite writes commit as one transaction when the block exits, and subscribers are notified after the commit.
- Batches nest: an atomic function may call another, and the transaction commits when the outermost one exits. Subscribers are synchronous callbacks that may only call queue.put_nowait. A subscriber that calls emit raises.
- A unit test walks the ast of every @atomic function and fails on Await, AsyncFor or AsyncWith.

### Who emits what
| Component | Emits | Reads |
| Ingest | message_logged | nothing |
| Router | message_classified, request_created, request_amended, request_cancelled, agent_woken | board (candidates) |
| Agent harness | request_started, agent_phase, agent_folded, agent_retired, tool_started, tool_finished, answer_drafted | board (its own thread) |
| Sequencer | answer_submitted, gate_verdict, reply_posted | board, router progress |
| Supervisor | agent_spawned, agent_crashed, request_restarted, request_failed | board, agent tasks |
The router and the sequencer hold no task context. They own classification, ordering and delivery. Task context lives only in agents. This is why they are not a 'root' in the sense the background post argues against.

### Requests, threads and agents
- A request is the unit of accountability: one version, one final outcome.
- A thread is a root request plus its follow-ups. thread_id is the id of the root request. Requests in one thread are worked serially, in creation order, by design: a follow-up needs its parent's result.
- An agent owns one thread and is the unit of context. It persists for as long as its thread is active, so a follow-up or late amendment goes to the agent that did the work.
- An agent's durable state is the board. If it retires or crashes, a replacement is seeded from the board record of its thread.
- Different threads run concurrently. That is where the system's parallelism comes from.

## 4. Data model
One SQLite table of events is the source of truth. All other state is rebuilt by folding it.

### 4.1 Events
```
CREATE TABLE events (
  eid      INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id  TEXT NOT NULL,
  t        REAL NOT NULL,   -- engine clock, seconds
  ts       TEXT NOT NULL,   -- ISO wall time, display only
  type     TEXT NOT NULL,
  actor    TEXT NOT NULL,   -- ingest | router | agent:id> | sequencer | supervisor | system
  payload  TEXT NOT NULL    -- JSON
);
CREATE INDEX events_chat ON events(chat_id, eid);
```

- Every event is a pydantic model: the envelope {eid, chat_id, t, ts, type, actor, payload} plus a typed payload. This is also the wire format for the API and trace files.
- t is loop.time() - loop_origin + t_offset. t_offset is the largest t already in the database at startup, or 0. This keeps t non-decreasing across a restart. Never use time.time() for t, latencies or deadlines.
- Events that change a request carry the full request row after the change in payload.request. Events that change an agent carry the full agent row in payload.agent. The frontend reducer then only upserts rows.
- The simulator uses an in-memory SQLite database. The store uses the synchronous stdlib sqlite3 module and no executors or threads.
| Type | Actor | Payload beyond the request or agent row |
| run_started | system | scenario, mode, seed, config |
| run_finished | system | reason (quiescent or time_cap) |
| message_logged | ingest | message |
| message_classified | router | seq, kind, target, confidence, method (rule, model, oracle, heuristic, default), reason, latency_ms |
| request_created | router | request |
| request_amended | router | request, by, seq, cause (message, dependency) |
| request_started | agent | request, agent_id |
| request_restarted | supervisor | request, agent_id |
| request_cancelled | router | request, by, seq |
| request_failed | supervisor | request, reason |
| agent_spawned | supervisor | agent, seeded (bool) |
| agent_woken | router or supervisor | agent_id, request_id |
| agent_phase | agent | agent |
| agent_folded | agent | agent, request_id, from_version, to_version |
| agent_retired | agent | agent, reason (idle, context) |
| agent_crashed | supervisor | agent, error |
| tool_started | agent | agent_id, request_id, tool, args |
| tool_finished | agent | agent_id, request_id, tool, ms, ok |
| answer_drafted | agent | agent_id, request_id, stamp |
| answer_submitted | sequencer | agent_id, request_id, stamp, barrier |
| gate_verdict | sequencer | request_id, stamp, version, verdict (ok, stale, duplicate, dep_unsettled, dropped) |
| reply_posted | sequencer | message, request, kind (answer, correction, cancel_ack, failure) |

### 4.2 In-memory state
```
class Message:                 # a chat message, inbound or reply
    chat_id: str
    seq: int                   # starts at 1
    sender: str                # persona name, or 'agent'
    is_agent: bool
    text: str
    reply_to: int | None       # seq of the message this replies to
    mentions_agent: bool       # inbound only: '@agent' in text, case-insensitive
    request_id: str | None     # replies only
    version: int | None        # replies only: the stamp; None for cancel_ack and failure
    reply_kind: str | None     # replies only
    t: float

class Turn:                    # one contribution to a request
    seq: int
    sender: str
    text: str
    kind: str                  # 'create' | 'amend' | 'dep_changed'

class Request:
    id: str                    # 'chat_id>:seq of creating message>'
    label: str                 # 'R1', 'R2', ... in creation order per chat
    chat_id: str
    thread_id: str             # id of the thread's root request
    depends_on: str | None     # always a request in the same thread
    origin_seq: int
    requester: str
    turns: list[Turn]
    version: int               # seq of the latest turn
    emitted: int | None        # stamp of the latest posted answer or correction
    last_reply_seq: int | None # seq of the latest posted answer or correction
    status: str                # 'active' | 'cancelled' | 'failed'
    phase: str                 # see the table below; maintained by the reducer
    settled: bool              # status != 'active' or emitted == version; maintained by the reducer
    low_confidence: bool       # the router took a default reading
    default_reading: str | None  # e.g. 'treated as a new request'
    restarts: int
    created_t: float
    started_t: float | None    # first request_started
    updated_t: float           # bumped by created, amended, started, restarted, reply_posted

class AgentInfo:
    id: str                    # 'A1', 'A2', ... per chat
    chat_id: str
    thread_id: str
    live: bool
    phase: str                 # 'queued' | 'thinking' | 'tool' | 'submitting' | 'idle' | 'retired' | 'crashed'
    current_request: str | None
    current_tool: str | None
    applied: dict[str, int]    # request_id -> version folded in
    steps: int
    input_tokens: int          # last reported context size
    idle_since_t: float | None

class ChatState:
    chat_id: str
    messages: dict[int, Message]      # by seq
    requests: dict[str, Request]      # insertion order = creation order
    threads: dict[str, str | None]    # thread_id -> live agent id, or None
    agents: dict[str, AgentInfo]
    routed_seq: int                   # highest inbound seq the router has applied
    last_inbound_seq: int
    next_seq: int
```

state.apply(chat_state, event) is the only code that mutates ChatState. It uses nothing but the event: no clocks, no I/O, no randomness. Never iterate a set anywhere in the engine; use lists or sorted order so runs are deterministic.
Request phase, set by the reducer
| Event | Phase becomes |
| request_created, request_restarted | queued |
| request_started | working if emitted is None, else correcting |
| request_amended | correcting if emitted is set; otherwise unchanged |
| reply_posted (answer or correction) | answered |
| request_cancelled | cancelled |
| request_failed | failed |
Thread liveness, set by the reducer: agent_spawned sets threads[thread_id] to the agent id. agent_retired and agent_crashed set it to None and mark the agent not live.

### 4.3 The board
'The board' is the requests and threads maps. It is a projection of the event log, not a separate store.
```
board.get(request_id) -> Request
board.candidates(chat_id, now) -> list[Request]        # for the router, section 5.2
board.thread_requests(thread_id) -> list[Request]      # creation order
board.unsettled(thread_id) -> list[Request]            # active and not settled, creation order
board.in_flight_dependents(request_id) -> list[Request]  # active, emitted is None, transitive
board.live_agent(thread_id) -> AgentInfo | None
```

## 5. Component specs
Five components share the event store: ingest, router, agents, sequencer and supervisor. The pseudo-code below is normative for control flow; names may change, the order of checks may not.

### 5.1 Ingest
```
@atomic
def post_message(chat_id, sender, text, reply_to=None) -> Message:
    msg = Message(seq=state.next_seq, sender=sender, text=text, reply_to=reply_to, ...)
    emit(message_logged(msg))
    router_queue[chat_id].put_nowait(msg.seq)
    return msg
```

A message is logged the instant it arrives, before any classification. reply_to must be an existing seq in the same chat, otherwise HTTP 400.

### 5.2 Router
One worker task per chat. It takes inbound messages in seq order and never handles two at once for the same chat.
```
class Kind(Enum): NEW; AMEND; FOLLOW_UP; CANCEL; CHATTER

@dataclass
class Decision:
    kind: Kind
    target: str | None      # request id
    confidence: float
    reason: str
    method: str             # rule | model | oracle | heuristic | default

class Classifier(Protocol):
    async def classify(self, msg: Message, cands: list[Request], recent: list[Message]) -> Decision: ...

async def router_worker(chat_id):
    while True:
        seq = await router_queue[chat_id].get()
        msg = state.messages[seq]
        try:
            cands = board.candidates(chat_id, now())
            d = rules.classify(msg, cands)                       # sync; None if no rule fires
            if d is None:
                d = await asyncio.wait_for(classifier.classify(msg, cands, recent(6)), ROUTER_TIMEOUT_S)
            d = validate(d, msg, cands)                          # sync; may downgrade
        except Exception as e:                                   # timeout, API error, bug
            d = default_decision(msg, cands, proposed=None, reason=repr(e))
        apply(msg, d)                                            # @atomic
```

The worker must always reach apply, because every agent submission waits for the router to catch up. The supervisor restarts the worker if its task ever exits, and re-enqueues inbound seqs above routed_seq.
Classification kinds
| Kind | Meaning | Effect |
| NEW | A new, independent request addressed to the agent | New request, new thread, new agent |
| AMEND(target) | Changes what the right answer to an existing request is | Same request, new version, same thread |
| FOLLOW_UP(target) | A further request that leans on an existing one, whose answer still stands | New request in the target's thread, depends_on = target |
| CANCEL(target) | Withdraws a request | Request cancelled |
| CHATTER | Not for the agent | Nothing |
The three questions the classifier answers, in order
- Is it addressed to the agent, or about one of the agent's requests? If not: CHATTER.
- Does it change what the right answer to a candidate request is? If so: AMEND.
- Does it lean on a candidate request whose answer still stands on its own? If so: FOLLOW_UP. Otherwise: NEW.
Candidates. board.candidates returns active requests that are unsettled, plus settled active requests with updated_t within CANDIDATE_WINDOW_S. Cap at 12, most recently updated first. Each is rendered for the classifier as: label, requester, all turns (each truncated to 200 characters), phase, seconds since last activity.
Resolving reply_to. A reply_to seq resolves to a request if it is that request's origin_seq, the seq of one of its turns, or the seq of one of its replies.
A sender's requests. A request 'belongs to' a sender if they are its requester or wrote one of its turns.
Rules (live mode; run first, no model call)
| Rule | Condition | Decision |
| R0 | Sender is the agent | Never enqueued |
| R1 | No @agent; reply_to does not resolve to a request; the sender has no active request updated within AMEND_WINDOW_S | CHATTER |
| R2 | Text matches the cancel pattern (never mind, nevermind, cancel that, forget it, scrap that); the target is active and the sender is its requester; and either reply_to resolves to the target, or the message has @agent and the sender has exactly one active unsettled request | CANCEL(target) |
| R3 | @agent present; no reply_to; the sender has no active request updated within AMEND_WINDOW_S | NEW |
Everything else goes to the classifier. When reply_to resolves to a request, pass it as a hint. In the simulator the rules are off and the oracle decides; a unit test asserts that for every scenario message the rules return either None or the scenario's expected label.
Decision: someone who has no part in a request must use reply-to or @agent to affect it. Their unaddressed messages are chatter by R1.
Validation (always on, after any decision)
- AMEND, FOLLOW_UP and CANCEL need a target that is in the candidate list. Otherwise: low confidence.
- NEW needs @agent, or a reply_to that points at an agent reply. Otherwise: CHATTER.
- CANCEL needs an active target whose requester is the sender. Otherwise: CHATTER.
- Confidence below ROUTER_MIN_CONFIDENCE: low confidence.
The non-destructive default (low confidence, timeout or error)
- The message has @agent: NEW, low_confidence = True, default_reading = 'treated as a new request'.
- Else reply_to resolves to an active request T, or the classifier proposed a valid target T: FOLLOW_UP(T), low_confidence = True, default_reading = 'treated as a follow-up to <label>'.
- Else exactly one active unsettled request T belongs to the sender: FOLLOW_UP(T), flagged the same way.
- Else CHATTER.
Record method = 'default'. Decision: the default never alters or cancels an existing request. A wrong FOLLOW_UP costs one extra reply; a wrong AMEND silently changes someone's answer.
Apply
```
@atomic
def apply(msg, d):
    if state.routed_seq >= msg.seq: return                 # already applied (restart safety)
    emit(message_classified(msg.seq, d))                   # reducer sets routed_seq = msg.seq
    if d.kind == NEW:
        r = make_request(msg, thread_id=None, depends_on=None)        # thread_id = its own id
        emit(request_created(r))
        supervisor.spawn(r.thread_id, seeded=False)
    elif d.kind == FOLLOW_UP:
        t = board.get(d.target)
        r = make_request(msg, thread_id=t.thread_id, depends_on=t.id)
        emit(request_created(r))
        wake_or_spawn(t.thread_id, r.id)
    elif d.kind == AMEND:
        t = board.get(d.target)
        emit(request_amended(with_turn(t, msg, 'amend'), cause='message'))
        for dep in board.in_flight_dependents(t.id):
            emit(request_amended(with_turn(dep, msg, 'dep_changed'), cause='dependency'))
        wake_or_spawn(t.thread_id, t.id)
    elif d.kind == CANCEL:
        t = board.get(d.target)
        emit(request_cancelled(t, by=msg.sender, seq=msg.seq))
        sequencer.post_cancel_ack(t.id, reply_to=msg.seq)
        wake_if_live(t.thread_id, t.id)                     # so the agent stops
    caught_up[chat_id].notify()

def wake_or_spawn(thread_id, request_id):                   # sync, called inside apply
    a = board.live_agent(thread_id)
    if a: emit(agent_woken(a.id, request_id)); agent_objects[a.id].wake.set()
    elif board.unsettled(thread_id): supervisor.spawn(thread_id, seeded=True)
```

- with_turn(r, msg, kind) returns the request with a new Turn and version = msg.seq. A dep_changed turn's text is The request this depends on changed: <msg.text>.
- Request ids derive from the creating seq, and apply returns early if the seq was already applied, so a crash and replay cannot create a second request.
- Decision: an amendment bumps dependents only while they are in flight (no answer yet). A dependent that was already answered is left alone.
- Decision: when two people amend a request in conflicting ways, the latest message wins. The reply credits everyone who amended.
- Decision: cancelling an already answered request is honoured: it gets the ack and no further corrections. Dependents of a cancelled or failed request keep running; their version is not bumped, and the agent is told through its conversation (section 5.3).

### 5.3 Agents
An agent is a harness (deterministic code: the loop, wake-ups, stamps, the gate protocol) driving a brain (whatever decides the next action). Two brains implement one interface: LLMBrain (Claude) and MockBrain (scripted). The harness is identical in every mode, so the simulator tests the real control flow.
```
@dataclass
class ToolCall:  id: str; name: str; args: dict
@dataclass
class ToolCalls: calls: list[ToolCall]
@dataclass
class Submit:    request_label: str; text: str; tool_use_id: str | None
@dataclass
class Abandon:   reason: str
Action = ToolCalls | Submit | Abandon

class Brain(Protocol):
    async def next_action(self, convo: 'Conversation') -> Action: ...

class Conversation:
    current_label: str | None          # the request the harness is working on
    stamp: int                         # applied version of the current request
    fold_count: dict[str, int]         # request_id -> number of fold() calls that added turns
    was_answered: dict[str, bool]      # request_id -> had a posted answer when work_on began
    messages: list[dict]               # Anthropic message format; only LLMBrain reads this
    def queue_text(self, text): ...              # goes into the next user message, after any tool results
    def add_assistant(self, blocks): ...
    def add_tool_result(self, tool_use_id, content, is_error=False): ...
    def close_open_tools(self, reason): ...      # an error result for every unanswered tool_use
    def flush(self): ...                         # build the next user message: tool results first, then queued text
    def validate(self): ...
```

The wake-up is only a signal. The board is the truth. A wake-up carries no content. On every wake and at every step boundary the harness compares the board's version of its requests with applied and folds in the turns it has not seen. Rapid amendments coalesce for free, and a missed signal cannot lose an amendment while the agent lives.
```
async def agent_loop(self):
    try:
        while True:
            self.wake.clear()                       # clear, then read the board, then wait. Never reorder.
            req = self.next_request()               # first active unsettled request in my thread, creation order
            if req is None:
                slots.release(self.thread_id)       # no-op if not held
                self.set_phase('idle')
                try:
                    await asyncio.wait_for(self.wake.wait(), KEEP_ALIVE_S)
                except asyncio.TimeoutError:
                    if self.try_retire('idle'): return
                continue
            self.set_phase('queued')
            await slots.acquire(self.thread_id)     # idempotent for a holder; held until the thread has no unsettled work
            await self.work_on(req)
            if self.input_tokens > AGENT_CONTEXT_TOKEN_LIMIT and self.try_retire('context'): return
    finally:
        supervisor.on_agent_exit(self)              # @atomic, runs on return, exception and cancellation

@atomic
def try_retire(self, reason) -> bool:
    if self.next_request() is not None or self.wake.is_set(): return False
    emit(agent_retired(self.info, reason))          # reducer: threads[thread_id] = None, live = False
    return True

async def work_on(self, req):
    emit(request_started(req, self.id))
    self.fold(req)
    steps_since_fold = 0; total = 0
    while True:
        if steps_since_fold >= MAX_STEPS or total >= 4 * MAX_STEPS:
            supervisor.fail(req.id, 'step limit reached'); return
        self.set_phase('thinking')
        async with llm_permits:
            action = await self.brain.next_action(self.convo)     # LLMBrain calls convo.flush() and validate() first
        steps_since_fold += 1; total += 1

        # ---- step boundary: synchronous until the next await ----
        self.note_ended_requests()                  # queue '[R1 was cancelled]' or '[R1 failed]' once per ended request in my thread
        r = board.get(req.id)
        if r.status != 'active':
            self.convo.close_open_tools('Interrupted: this request ended.'); return
        if self.earlier_unsettled(req):             # an earlier request in my thread now needs work
            self.convo.close_open_tools('Interrupted: an earlier request changed. Handle it first.'); return
        if r.version > self.applied[req.id]:
            if isinstance(action, Submit):          # the draft is already stale: do not submit it
                self.convo.close_open_tools('Not posted: the request changed.')
                self.fold(req); steps_since_fold = 0; continue
            self.fold(req); steps_since_fold = 0    # tool calls still run; the update text follows their results

        if isinstance(action, ToolCalls):
            self.set_phase('tool')
            results = await asyncio.gather(*(self.run_tool(req, c) for c in action.calls))
            for c, res in zip(action.calls, results): self.convo.add_tool_result(c.id, res.text, res.is_error)
        elif isinstance(action, Submit) and action.request_label != req.label:
            self.convo.add_tool_result(action.tool_use_id, 'You are working on ' + req.label + '. Submit that request.', True)
        elif isinstance(action, Submit):
            self.set_phase('submitting')
            emit(answer_drafted(self.id, req.id, self.applied[req.id]))
            if SUBMIT_DELAY_S: await asyncio.sleep(SUBMIT_DELAY_S)
            v = await sequencer.submit(self.id, req.id, self.applied[req.id], action.text)
            if v.kind in ('ok', 'duplicate'):
                self.convo.add_tool_result(action.tool_use_id, 'Posted.'); return
            if v.kind == 'dropped':
                self.convo.add_tool_result(action.tool_use_id, 'Not posted: the request ended.', True); return
            if v.kind == 'dep_unsettled':
                self.convo.add_tool_result(action.tool_use_id, 'Not posted yet: an earlier request must be settled first.', True); return
            if v.kind == 'stale':
                self.convo.add_tool_result(action.tool_use_id, 'Not posted: the request changed. Revise and submit again.', True)
                self.fold(req); steps_since_fold = 0
        elif isinstance(action, Abandon):
            supervisor.fail(req.id, action.reason); return
```

- fold(req) is synchronous. For each turn with seq greater than applied.get(req.id, 0) it queues one text line, [R1, message 8, from Carol] include ETH too (for the creating turn: [New request R3, message 6, from Bob] and the same for SOL). If the request is low_confidence, it appends  (The router was unsure; <default_reading>.). It then sets applied[req.id] = version, increments fold_count[req.id] if it added anything, and emits agent_folded.
- A newer version seen at a step boundary produces agent_folded, never a gate_verdict. Only a message that is logged but not yet classified when the agent submits (the barrier window) produces a stale verdict.
- Only steps since the last fold count toward MAX_STEPS, so amendments cannot exhaust the limit. 4 * MAX_STEPS is the hard cap.
- The work slot is held from the first request until the thread has nothing unsettled, including across the preemption path, so an amended thread is not sent to the back of the queue.
- After a preemption or dep_unsettled, agent_loop picks the earliest unsettled request next, which is the one that caused it.
- Tool calls in one step run concurrently with asyncio.gather. This is the only fan-out in P1.
- Decision: one conversation per agent, shared by all requests in its thread.
Conversation validity (live mode). Before every model call, convo.validate() asserts: every assistant tool_use id has exactly one tool_result in the next user message; tool_result blocks come before text blocks in that message; roles alternate (adjacent user content is merged into one message). Every exit path from work_on above closes its open tool calls first. This is why Conversation queues text and builds the user message in flush().
Seeding. A replacement agent for an existing thread starts with a conversation built from the board. For each request in the thread, in creation order: one user message holding its turns with seq at most emitted (rendered as in fold), then one assistant text message holding its last posted answer or correction, then a user note if it was cancelled or failed. Set applied[r.id] = r.emitted or 0. Requests with no answer yet contribute nothing and are folded normally when worked. Merge adjacent user messages.

### 5.4 Sequencer
The only component that posts replies.
```
@dataclass
class Verdict:
    kind: str                       # ok | stale | duplicate | dep_unsettled | dropped
    dep: str | None = None
    reply_seq: int | None = None

async def submit(agent_id, request_id, stamp, text) -> Verdict:
    chat = chat_of(request_id)
    barrier = state[chat].last_inbound_seq                 # snapshot, read synchronously on entry
    emit(answer_submitted(agent_id, request_id, stamp, barrier))
    while state[chat].routed_seq  barrier:                # wait for the router to catch up to the barrier
        await caught_up[chat].wait()
    return _gate_and_post(request_id, stamp, text)

@atomic
def _gate_and_post(request_id, stamp, text) -> Verdict:
    r = board.get(request_id)
    if r.status != 'active':                 return verdict('dropped')
    if stamp != r.version:                   return verdict('stale')
    d = board.get(r.depends_on) if r.depends_on else None
    if d and not d.settled:                  return verdict('dep_unsettled', dep=d.id)
    if r.emitted == stamp:                   return verdict('duplicate')
    kind = 'answer' if r.emitted is None else 'correction'
    reply_to = r.origin_seq if kind == 'answer' else r.last_reply_seq
    msg = Message(seq=state.next_seq, sender='agent', is_agent=True, text=text, reply_to=reply_to,
                  request_id=r.id, version=stamp, reply_kind=kind)
    emit(gate_verdict(r.id, stamp, r.version, 'ok'))
    emit(reply_posted(msg, kind))                          # reducer sets emitted, last_reply_seq, phase, settled
    return Verdict('ok', reply_seq=msg.seq)
```

- verdict(...) emits a gate_verdict event for every outcome, including refusals. The UI and the checker depend on it.
- The barrier wait is bounded: it covers only messages that arrived before submission, the router always reaches apply, and the router never waits on agents, so there is no cycle. Implement the catch-up signal as a per-chat asyncio.Event that apply sets; a waiter clears it and re-checks the loop condition.
- post_cancel_ack(request_id, reply_to) and post_failure(request_id, reason) are synchronous helpers called from inside other atomic blocks. They post kinds cancel_ack (text Cancelled., reply_to the cancelling message) and failure (text I couldn't complete this: <reason>., reply_to the originating message), both with version = None.
- Replies are whole messages, so two replies cannot interleave.

### 5.5 Supervisor
```
def spawn(thread_id, seeded):                # sync; idempotent per thread; callable inside atomic blocks
    if board.live_agent(thread_id): return
    a = new_agent(thread_id, seeded)         # ids A1, A2, ... per chat
    emit(agent_spawned(a.info, seeded))      # reducer: threads[thread_id] = a.id
    a.task = asyncio.create_task(a.agent_loop())

@atomic
def on_agent_exit(agent):                    # from agent_loop's finally
    slots.release(agent.thread_id); slots.forget_waiter(agent.thread_id)
    if agent.info.live:                      # not retired: an exception, or cancelled by the kill endpoint
        emit(agent_crashed(agent.info, error))
        for r in board.unsettled(agent.thread_id):
            if r.restarts >= AGENT_RESTARTS: fail(r.id, 'the worker crashed repeatedly')
            else: emit(request_restarted(r, agent.id))          # reducer: restarts += 1
    if board.unsettled(agent.thread_id): spawn(agent.thread_id, seeded=True)   # also the safety net after a retire

@atomic
def fail(request_id, reason):
    r = board.get(request_id)
    if r.status != 'active': return
    emit(request_failed(r, reason))
    sequencer.post_failure(r.id, reason)
    wake_if_live(r.thread_id, r.id)
```

- Deadlines. A watchdog task checks once a second and calls fail(r.id, 'timed out') for any active unsettled request with started_t set whose updated_t is older than REQUEST_DEADLINE_S. Requests that have never started (queued for a slot, or behind an earlier request in their thread) are exempt.
- Kill endpoint. Cancels the agent's task. on_agent_exit does the rest.
- Model errors are not crashes. LLMBrain retries rate-limit and 5xx errors itself with backoff (section 6.2). Only an error that survives those retries propagates and counts as a crash.
- Process restart (only with chorus serve --recover; the default is a fresh database). After folding all events: emit agent_crashed(error='process restart') for every agent the folded state lists as live; re-enqueue inbound messages with seq above routed_seq; spawn a seeded agent for every thread with unsettled requests. Replies are deduplicated on (request_id, stamp), so redoing work cannot double-post.

### 5.6 Limits and backpressure
```
class WorkSlots:                     # one per chat, capacity MAX_ACTIVE_THREADS_PER_CHAT
    async def acquire(self, thread_id): ...   # returns at once if the thread already holds a slot; FIFO among waiters;
                                              # on CancelledError: remove the waiter, or release the slot if it was just granted
    def release(self, thread_id): ...         # no-op if not held; grants the slot to the next waiter
    def forget_waiter(self, thread_id): ...
```

- llm_permits is a plain asyncio.Semaphore(MAX_CONCURRENT_LLM) used with async with, which is cancellation-safe.
- Serial mode, the demo's baseline, is a run with MAX_ACTIVE_THREADS_PER_CHAT = 1: the same code, visibly building a backlog.

### 5.7 Configuration
All settings come from environment variables, loaded with pydantic-settings from .env. A scenario or an API call may override any of them per chat.
| Variable | Default | Meaning |
| ANTHROPIC_API_KEY | none | If absent, live mode is unavailable |
| ROUTER_MODEL | claude-haiku-5-5 | Classifier model |
| AGENT_MODEL | claude-sonnet-5-5 | Agent model |
| ROUTER_TIMEOUT_S | 8 | Classifier call timeout |
| ROUTER_MIN_CONFIDENCE | 0.6 | Below this, apply the default |
| AMEND_WINDOW_S | 45 | Recency window in rules R1 and R3 |
| CANDIDATE_WINDOW_S | 600 | How long settled requests stay visible to the router |
| KEEP_ALIVE_S | 120 | Agent idle time before retiring |
| AGENT_CONTEXT_TOKEN_LIMIT | 60000 | Retire at the next idle point above this |
| MAX_STEPS | 12 | Brain actions since the last fold |
| REQUEST_DEADLINE_S | 120 | Fail a started, unsettled request after this |
| AGENT_RESTARTS | 2 | Seeded restarts per request before failing it |
| MAX_ACTIVE_THREADS_PER_CHAT | 8 | Work slots per chat |
| MAX_CONCURRENT_LLM | 4 | Global model-call permits |
| SUBMIT_DELAY_S | 0 | Fault-injection delay between drafting and submitting |
| TOOL_LATENCY_SCALE | 1.0 | Multiplies every mock tool latency |
| DB_PATH | data/chorus.db | SQLite file |

## 6. Model usage
Live mode makes two kinds of Claude call: one small classification per message the rules do not settle, and a tool-use loop per agent. Use the official anthropic Python SDK with AsyncAnthropic.
Verify against current documentation before writing this code (docs.claude.com: Messages API, tool use, models). This spec's API details are from memory and may be out of date. In particular confirm: the model ids in section 5.7; whether temperature is accepted by the chosen models; that a forced tool_choice works with the model's default thinking settings; the set of stop_reason values; and the ordering rules for tool_result blocks. Where the docs disagree with this spec, follow the docs and note it in WRITEUP.md.
At server startup with a key present, make one minimal call per configured model. If either fails, log a clear message and mark live mode unavailable instead of crashing. Never log or commit the key. Ship .env.example with variable names only.

### 6.1 Router classifier (LLMClassifier)
- One call per message. max_tokens 300, lowest-variance settings the model accepts, SDK max_retries 1. The router wraps it in asyncio.wait_for(ROUTER_TIMEOUT_S).
- Structured output through a forced tool call: define a classify tool and set tool_choice to it.
```
{
  "name": "classify",
  "description": "Record how the new chat message relates to the assistant's requests.",
  "input_schema": {
    "type": "object",
    "properties": {
      "kind": {"type": "string", "enum": ["NEW", "AMEND", "FOLLOW_UP", "CANCEL", "CHATTER"]},
      "target": {"type": ["string", "null"], "description": "Request label such as R2, or null"},
      "confidence": {"type": "number", "description": "0 to 1"},
      "reason": {"type": "string", "description": "One short sentence"}
    },
    "required": ["kind", "target", "confidence", "reason"]
  }
}
```

- The classifier maps the returned label to a request id. A missing tool call, an unknown label or malformed input raises, which the router turns into the default.
- System prompt, in substance: you route messages for an assistant called @agent in a group chat; you classify and never answer; the five kinds and the three questions from section 5.2; additive scope on the same deliverable is AMEND, a new deliverable that leans on an old one is FOLLOW_UP; if unsure between AMEND and FOLLOW_UP, choose FOLLOW_UP and lower your confidence; banter that merely mentions an asset is CHATTER. Include six worked examples drawn from the scenarios in section 10.
- User content: the candidate list, the last 6 chat messages with sender and seq, then the new message with sender, seq, whether it mentions the agent, and the reply-to hint if any.
- The router is stateless. Its input is bounded by the candidate cap, not by chat length.

### 6.2 Agent brain (LLMBrain)
A standard tool-use loop over the Messages API, max_tokens 1500. On each next_action call it runs convo.flush() and convo.validate(), sends convo.messages, appends the response's content blocks as the assistant message, records usage.input_tokens, and maps the response to an Action:
| Response | Action and bookkeeping |
| One or more tool calls, none of them submit_answer | ToolCalls |
| Exactly one submit_answer, alone | Submit(request_label, text, tool_use_id) |
| submit_answer together with other tools | ToolCalls for the others; the brain adds an error result for the submit: 'Call submit_answer on its own, after the other tools return.' |
| More than one submit_answer | The first is the Submit; the brain adds an error result for each other one |
| Text only, turn ended, first time for this request | Queue 'Call submit_answer to finish <label>.' and call the model again |
| Text only, turn ended, second time | Submit(current_label, text, tool_use_id=None) |
| Output cut off at the token limit | Drop the truncated assistant message, queue 'Your reply was cut off. Be briefer.', retry once; then Abandon('response too long') |
| A refusal or any other stop reason | Abandon(<stop reason>) |
add_tool_result with tool_use_id=None does nothing.
Errors. Set SDK max_retries to 4. Around the call, also catch rate-limit, 5xx and connection errors and retry with backoff of 1, 2, 4 and 8 s. Only after that does the exception propagate and count as an agent crash.
System prompt, in substance: you are @agent, an assistant in a group chat about crypto markets; you own one thread of related requests, labelled R1, R2 and so on; new requests and updates arrive as bracketed lines; an update always overrides earlier wording, and when two updates conflict the later one wins; work on the request you were most recently told to, and finish it by calling submit_answer with its label; if submit_answer returns an error, do what it says and call it again; keep answers short and suited to a chat; start the answer by addressing the requester by name; credit by name anyone else whose update you applied; a correction to an answer you already posted is a complete replacement that begins 'Updated:' and says what changed; if a line says the router was unsure, state in one sentence which reading you took; if a request cannot be done with your tools, say so in the answer.

### 6.3 Tools
All market data comes from MarketData, a deterministic mock: values are a pure function of (asset, day, hour) and a fixed seed, derived with hashlib.sha256 (never the built-in hash). Each tool sleeps for its latency multiplied by TOOL_LATENCY_SCALE, so slow and fast requests both exist.
| Tool | Arguments | Returns | Latency |
| get_price | asset | Spot price | 0.4 s |
| get_funding_rates | asset, days (1 to 90), granularity (daily or hourly) | Mean, min, max, latest, and at most 30 rows | 0.15 s per day requested |
| get_open_interest | asset | Open interest and 24 h change | 0.6 s |
| submit_answer | request (label), text | The gate's verdict | Handled by the harness, not executed as a tool |
Supported assets: BTC, ETH, SOL, AVAX, DOGE. An unknown asset returns an error result the model can relay. There are no tools with side effects in P1 (see stretch S2).

### 6.4 Mock mode
OracleClassifier. Returns the scenario's expect label for the message, with expect.confidence (default 1.0), after sleeping mock.router_latency_by_message[id] or mock.router_latency (default 0).
Typed messages in a mock chat (no scenario label): @agent gives NEW; else a reply_to that resolves to an active request gives AMEND; else exactly one active unsettled request belonging to the sender gives AMEND; else CHATTER. Record method = 'heuristic'.
MockBrain. Scripted and deterministic. It may read the board. Per request it keeps remaining (a list of step durations) and seen (a fold count).
```
async def next_action(self, convo):
    rid = current request id
    if rid not in self.state:                         # first sight of this request by this brain
        answered = convo.was_answered[rid]
        self.state[rid] = State(remaining=[] if answered else list(script.steps),
                                seen=0 if answered else 1)
    s = self.state[rid]
    while s.seen  convo.fold_count[rid]:             # each later fold adds the refold steps once
        s.remaining += script.refold_steps; s.seen += 1
    if s.remaining:
        return ToolCalls([ToolCall(new_id(), 'noop', {'seconds': s.remaining.pop(0)})])
    return Submit(convo.current_label, canonical(rid, convo.stamp), tool_use_id=None)
```

- The noop tool sleeps for seconds and returns nothing. It is not scaled by TOOL_LATENCY_SCALE.
- A step is consumed when returned, even if the harness then discards it.
- A request with no script uses steps: [2.0], refold_steps: [1.0].
- A replacement brain after a crash starts from an empty state, so an unanswered request replays its full script.
- Canonical rendering: canonical(rid, stamp) is <label>@<stamp>:  followed by the texts of that request's board turns with seq at most stamp, joined with |. It is computed from the board, never from the conversation.
- Mock mode needs no network and no key. In the simulator it is fully deterministic for a given scenario and seed.

## 7. Codebase layout and stack
The backend is a Python package served by FastAPI; the frontend is a Vite React app that the backend serves as static files in demo mode.
Stack. Python 3.11 or later, managed with uv. asyncio, fastapi, uvicorn, pydantic v2, pydantic-settings, anthropic, pyyaml, stdlib sqlite3. Tests: pytest, pytest-asyncio. Lint and types: ruff, mypy on src/. Frontend: Vite, React 18, TypeScript, Tailwind CSS, zustand; tests with vitest and one Playwright smoke test. No other services.
```
chorus/
  README.md
  WRITEUP.md
  Makefile
  pyproject.toml
  .env.example
  src/chorus/
    config.py            settings
    events.py            event models and envelope
    state.py             Message, Turn, Request, AgentInfo, ChatState, apply()
    store.py             EventStore: emit, batch, subscribe, rebuild; @atomic
    clock.py             VirtualTimeLoop, now()
    engine.py            Engine (all chats) and ChatRuntime (one chat's tasks and overrides)
    ingest.py
    router/
      rules.py
      classifier.py      Classifier protocol, OracleClassifier, HeuristicClassifier, validate(), default_decision()
      llm_classifier.py
      router.py          worker, apply(), wake_or_spawn()
      prompts.py
    agents/
      harness.py         agent_loop, work_on, fold, try_retire
      brain.py           Brain protocol, Action types, Conversation
      llm_brain.py
      mock_brain.py
      tools.py           tool registry and schemas
      market_data.py
      prompts.py
    sequencer.py
    supervisor.py
    limits.py            WorkSlots
    scenarios.py         YAML schema (pydantic), loader, ScenarioPlayer
    sim/
      runner.py          run a scenario on the virtual loop, return the trace
      invariants.py      check(trace) -> list[Violation]
      assertions.py      scenario assertion types
      metrics.py         latency, serial baseline, counts
      fuzz.py            random scenario generator
    api/
      app.py             FastAPI routes, static files
      ws.py              WebSocket fan-out
      schemas.py
    cli.py               chorus serve | sim | fuzz | record | eval-router | export-schema
  scenarios/             *.yaml
  traces/                scenario>.tag>.jsonl recorded runs (committed)
  evals/
    router_cases.jsonl
    results.md
  tests/
    unit/  sim/  api/
  web/
    package.json  vite.config.ts  index.html  playwright.config.ts
    src/
      main.tsx  App.tsx  api.ts
      state/  types.gen.ts  reducer.ts  store.ts  replay.ts
      components/  ChatPanel.tsx  Composer.tsx  StageStrip.tsx  Timeline.tsx  BoardTable.tsx
                   AgentCards.tsx  EventFeed.tsx  Transport.tsx  MetricsBar.tsx
    e2e/  smoke.spec.ts
```

### Makefile targets
| Target | Does |
| make setup | uv sync; npm ci in web/; install the Playwright browser |
| make test | ruff, mypy, pytest, vitest run |
| make e2e | Builds the web app, starts the server in mock mode, runs the Playwright smoke test |
| make fuzz SEEDS=500 | Fuzzer over seeds 0 to N-1; non-zero exit on any violation |
| make sim SCENARIO=worked_example | Runs one scenario in the simulator; prints the transcript, the verdict table, violations and metrics |
| make types | chorus export-schema to JSON Schema, then json-schema-to-typescript into web/src/state/types.gen.ts |
| make dev | Backend on :8000 with reload, Vite on :5173 with a proxy to it |
| make demo | Builds the web app and serves everything from :8000 with a fresh database |
| make record SCENARIO=... MODE=mock TAG=mock | Runs a scenario on the server engine and writes traces/<scenario>.<tag>.jsonl |
| make eval-router | Runs the router evals against the real model and rewrites evals/results.md |
The frontend's event and row types are generated from the pydantic models, so the two sides cannot drift. If the generator causes trouble, hand-write the types and add a vitest that parses every committed trace against them.

### HTTP and WebSocket API
Events use the envelope from section 4.1 everywhere. Errors are {detail: string} with a 4xx status.
| Method and path | Request body | Response |
| GET /api/config | none | {live_available: bool, router_model, agent_model, defaults: {...}} |
| POST /api/chats | {mode: 'mock' or 'live', overrides?: {...}} | 201 {chat_id} |
| POST /api/chats/{id}/messages | {sender, text, reply_to?: int} | 201 {seq, eid} |
| GET /api/chats/{id}/events?since=<eid> | none | {events: [...]} |
| WS /ws/chats/{id}?since=<eid> | none | One JSON event per text frame: the backlog after since, then live events. Server ping every 15 s |
| GET /api/scenarios | none | [{name, description, people, duration_s, live_ok, serial_baseline_median_s, concurrent_median_s}] |
| POST /api/scenarios/{name}/run | {mode: 'mock' or 'live', speed?: number, serial?: bool} | 201 {chat_id}: creates a fresh chat and starts the player |
| POST /api/chats/{id}/agents/{agent_id}/kill | none | 204 |
| GET /api/traces | none | [{name, scenario, tag, events: int, duration_s}] |
| GET /api/traces/{name} | none | {name, scenario, tag, events: [...]} |
- speed applies to mock runs only: it divides the scenario's message times and the mock step durations. Live runs ignore it.
- serial: true is shorthand for the override MAX_ACTIVE_THREADS_PER_CHAT = 1.
- The two baseline figures in GET /api/scenarios are computed once at startup by running each scenario through the simulator twice.
- WebSocket client behaviour: on disconnect, reconnect with since=<last eid seen> using backoff from 0.5 s to 5 s; drop any event with eid at most the last seen; show a 'reconnecting' pill meanwhile.

## 8. Testing
Correctness is shown by running the real engine on a virtual clock and checking every invariant over the trace, across scripted scenarios, a race sweep and a fuzzer.

### 8.1 Simulator and virtual time
The simulator runs the engine on an event loop whose clock jumps to the next timer instead of waiting. All engine code must use asyncio.sleep, asyncio.wait_for and loop.time(), never time.time() or time.sleep.
```
class VirtualTimeLoop(asyncio.SelectorEventLoop):
    def __init__(self):
        super().__init__()
        self._vt = 0.0
        real_select = self._selector.select
        def select(timeout=None):
            if timeout is None:
                raise RuntimeError('simulation deadlock: nothing scheduled')
            if timeout > 0:
                # jump straight to the next timer; avoids accumulating float error
                self._vt = self._scheduled[0]._when if self._scheduled else self._vt + timeout
            return real_select(0)
        self._selector.select = select
    def time(self):
        return self._vt
```

- This relies on asyncio internals. If it misbehaves on the installed Python, fall back to an injected Clock with its own timer heap. Either way the requirement is the same.
- Round t to 6 decimal places when writing events.
- Nothing in the simulator may use threads, executors or real I/O. The store uses in-memory SQLite.
- Determinism test: two runs of the same scenario and seed produce identical traces once ts is removed.
The runner. sim.runner.run(scenario, seed, overrides) -> list[Event] builds an engine, schedules the scenario's messages and kills, and stops at quiescence or the time cap.
- Quiescent means all of: every scenario message and kill has been delivered; routed_seq == last_inbound_seq; every request is settled; every live agent has phase idle. The runner checks this after each emitted event, then emits run_finished(reason='quiescent') and cancels all tasks.
- Time cap: the last scheduled message time, plus the sum of all scripted step and refold durations in the scenario, plus 60 s. Reaching it emits run_finished(reason='time_cap'), which is violation L1.

### 8.2 Invariant checker
invariants.check(events, mode, scenario=None) -> list[Violation] is a pure function over a trace. It rebuilds state with the same reducer, event by event, and asserts I1 to I12 and L1 from section 2. Each violation names the invariant, the event id and a one-line explanation. For live traces it skips I5, I9 and I11.
Unit-test the checker with hand-built bad traces, at least one per invariant, so a broken checker cannot pass silently.

### 8.3 Scenario tests
Every scenario in section 10 runs in the simulator under pytest. The test asserts zero violations and every entry in the scenario's assertions block.

### 8.4 Race sweep
tests/sim/test_race_sweep.py: one slow request and one amendment. Sweep the amendment's arrival from 200 ms before the agent's submission to 200 ms after, in 5 ms steps, crossed with router latencies of 0, 50 and 300 ms. Every run must be violation-free.
Classify each run by event order, not by time: if message_logged for the amendment has a lower eid than answer_submitted, the run must end with exactly one answer whose stamp is the amendment's seq and no correction. Otherwise it must end with an answer at the old stamp followed by exactly one correction.

### 8.5 Fuzzer
sim/fuzz.py builds a random scenario from a seed: 2 to 6 people; 5 to 40 messages over 10 to 60 s; a mix of new requests, amendments, follow-ups (including chains), cancels and chatter, where the generator knows each message's intent and writes it as the oracle label; random step scripts; router latency from 0 to 400 ms per message; a short KEEP_ALIVE_S in some runs; random agent kills; and sometimes a work-slot cap of 1 to 3. The generator only produces labels that survive validation (for example, cancels come from the requester).
make fuzz runs the seeds and, on the first failure, prints the seed, the violations and the scenario YAML, so it can be replayed with make sim.

### 8.6 Unit and API tests
- Reducer: each event type; rebuild(events) equals the live state after every scenario.
- Rules and validation: a table-driven test per rule, per validation downgrade and per branch of the default. Rules never contradict any scenario label.
- Sequencer: each verdict, the cancel ack and the failure reply.
- Harness: wake-up clearing (an idle agent suspends and later retires); retire racing a wake-up (sweep the amendment across the keep-alive expiry in 1 ms steps); kill while queued, while holding a slot, and mid-tool, with no slot leaked.
- @atomic: the ast test from section 3.
- LLMBrain with a stub client returning canned responses: text-only turn twice; get_price together with submit_answer; a wrong label; two submits; a cut-off reply; a stale refusal followed by a resubmit; a cancel while tool calls are pending; an update arriving while tool calls are pending. Each case asserts the resulting Action and that convo.validate() passes before the next call.
- LLMClassifier with a stub client: a valid result; malformed tool input; an unknown label; a timeout. The last three end in the default.
- Recovery: run half a scenario against a file database, drop the engine, start a new one with recovery, finish, and assert zero violations and no duplicate replies.
- Two chats: the same burst in two chats at once; no event in one chat references the other, and both pass the checker.
- API: post a message and read it back over the WebSocket; run a scenario end to end in mock mode; reconnect with since and receive no duplicates.

### 8.7 End-to-end smoke test
make e2e (Playwright, mock mode, speed 8): run worked_example from the UI and wait for the run to finish. Assert 7 human messages, 4 agent messages, one stale marker on the timeline, and that the board row for R1 shows equal version and posted values. Then open the worked_example.mock trace in replay mode, scrub to the start and to the end, and assert the same counts at the end and an empty chat at the start.

### 8.8 Router evals (live, needs the key)
evals/router_cases.jsonl: at least 40 labelled cases, each {candidates, recent, message, expect: {kind, target}}. Derive about half from the scenario labels. Hand-write the rest to cover: an ambiguous 'also X'; an amendment from a third person using reply-to; banter that mentions an asset; a cancel from a non-requester; a follow-up after a long gap; an @agent message that is a joke; additive scope ('and include ETH'); a full replacement ('actually do SOL instead').
make eval-router reports accuracy by kind, a confusion matrix, the share settled by rules, median latency, and the count of destructive errors (anything wrongly classified AMEND or CANCEL). Target: accuracy at least 85% and at most 2 destructive errors. If the target is missed, revise the prompt, for at most 3 rounds, then report the final figures as they are. Write the results to evals/results.md.

### 8.9 Metrics
sim/metrics.py computes per run: time to first reply per request (median and p95), the same for a serial run of the same scenario, counts of stale verdicts, corrections, folds and classifications by method. make sim prints them. The README results table is generated from this output.

## 9. Frontend and demo
One page shows the group chat beside a live view of the system, with a request timeline as the main picture of 'concurrent work, ordered output'. It runs in three modes, always shown in a badge: MOCK, LIVE (with the model id) or REPLAY.
```
+------------------------------+-----------------------------------------------+
| Chat                  [LIVE] | Log -> Router -> Agents -> Sequencer          |
|                              |   caption: 'Amends R1 to version 8'           |
|  Alice  @agent summarize ... +-----------------------------------------------+
|  Bob    @agent what's ETH .. | Timeline              0s    10s    20s    30s |
|  Carol  lol bob just open .. |  R1 BTC funding  [=====>=======>X====o]--o  |
|  Agent > Bob  ETH is at ...  |  R2 ETH price     [==o]                       |
|          R2 v2               |   R3 same for SOL      [==o]                  |
|  ...                         +-----------------------------------------------+
|                              | Board                                         |
|                              |  R1  BTC funding..  Alice  v8  posted 5  A1   |
|                              |  R2  ETH price      Bob    v2  posted 2  A2   |
| [Alice v] [message....] Send +-----------------------------------------------+
|                              | [Agents] [Events]   A1 R1 tool: get_funding.. |
+------------------------------+-----------------------------------------------+
| [Live|Replay] scenario [v] [Run]  |  >  ||  >|  1x  ======o=======  14.2 s  |
| in flight 2 | median reply 3.1 s | serial 11.4 s | stale refused 1 | corr. 0 |
+-------------------------------------------------------------------------------+
```

### 9.1 Layout and style
- Design for 1440 by 900 at 100% zoom, readable on a shared screen: base font 15 px, chat 40% of the width, system 60%.
- One light theme. Neutral greys, one accent colour, and red reserved for stale refusals and failures. Four muted persona colours in the chat only.
- The system column stacks: stage strip (one line), timeline, board, then a tabbed drawer for Agents and Events. Nothing else is on screen.
- Empty states: before any run, the chat shows 'Pick a scenario and press Run, or type a message', and the system column shows greyed placeholders.

### 9.2 State
UI state is a fold of events: reduce(state, event). It keeps messages by seq, and upserts the request and agent rows that events carry. Live and mock runs append events from the WebSocket. Replay holds a whole trace and an index; the visible state is the fold of events up to the index, recomputed from the start when scrubbing backward (traces are a few hundred events). Types come from types.gen.ts.

### 9.3 Chat panel
- Messages in seq order with persona colour and name. A message with reply_to shows a one-line quote of its parent.
- Agent replies show a small tag with the request label and stamp (R1 v8) and a correction badge when applicable. Corrections are indented under the reply they correct. Cancel acks and failures are shown muted.
- Clicking a message or a board row selects its request: its timeline row, board row and chat messages are highlighted.
- Composer (mock and live chats, not replay): persona picker (Alice, Bob, Carol, Dave), text box, an @agent insert button, and a 'reply' action on each message that sets reply_to.

### 9.4 Stage strip
Four stage labels in a row. When an event arrives, its stage is highlighted and a one-line caption is shown, for example 'Chatter, ignored', 'New request R2', 'Amends R1 to version 8', 'A1 folded the update into R1', 'Posted answer to R2'. Caption duration is 1.5 s divided by the playback speed. In step mode the caption of the current event stays up.
A stale verdict shows a red banner across the strip: 'Refused a stale answer to R1: stamp 5, version 8'. The banner stays until that request's next reply_posted. In replay, playback pauses on it automatically (a toggle turns this off). This is the moment the demo exists to show.

### 9.5 Timeline
One row per request, grouped by thread, with follow-ups indented under their root. The x axis is time since the chat's first event.
| Mark | Meaning |
| Bar, hatched | Created but not started (queued) |
| Bar, solid accent | Being worked |
| Small diamond on the bar | An amendment arrived |
| Small notch on the bar | The agent folded an update in |
| Red cross | A stale answer was refused at the gate |
| Filled dot | Answer posted |
| Ringed dot | Correction posted |
| Grey square | Cancelled or failed |
| Vertical line | The playhead (now, or the replay position) |
In a concurrent run the bars overlap; in a serial run they form a staircase. That contrast is the fastest way to show what the system does, so keep the time scale identical between the two runs of the same scenario.

### 9.6 Board, agents, events
- Board: one row per request: label, title (first 60 characters of the creating turn), requester, version, posted, agent, phase. A cell that just changed is briefly highlighted. Rows where posted is behind version are marked as owing a reply. Clicking a row expands its turns and replies.
- Agents tab: one card per live agent: id, thread, current request, phase, current tool, step count, context tokens, and an idle countdown from idle_since_t and KEEP_ALIVE_S. A 'kill' button outside replay. Retired and crashed agents show greyed for 5 s, then disappear.
- Events tab: the trace, newest last, auto-scrolling, each event rendered as one readable line with time and actor. Classifications show their method, with default and heuristic visibly tagged. In replay, clicking an event moves the playhead to it.

### 9.7 Transport and metrics bar
- Replay: pick a trace; play, pause, step forward, step back; speed 0.5x to 8x; a scrubber over time with tick marks at replies and red ticks at stale verdicts.
- Live or mock run: pick a scenario and a mode (live is disabled when live_available is false), optionally tick 'Serial baseline', press Run. The server creates a fresh chat and plays the scenario. The user can also type at any time.
- Metrics: requests in flight; median time to first reply so far; the precomputed serial and concurrent medians for the scenario; stale answers refused; corrections sent; share of messages classified without a model call.

### 9.8 Demo script (also goes in the README)
- Replay worked_example.mock. Play it; it pauses on the red banner. Walk through the board: the answer's stamp was behind the version, so it was refused, redone and posted once.
- Run burst in mock mode twice, first with 'Serial baseline' ticked, then without. The timeline shows a staircase, then overlapping bars; the metrics bar shows the difference.
- Run worked_example live with Claude. Its live triggers land one amendment mid-work (a fold-in), one as the answer is drafted (a gate refusal) and one after the reply (a correction).
- Type freely as two personas, then kill an agent mid-request and watch the seeded replacement answer once.
- Show make fuzz output and the router eval table.
If the network or the API is unavailable, replay the committed *.live traces for step 3.

### 9.9 Frontend tests
vitest: fold each committed trace and snapshot the final state; folding to index N-1 directly equals folding to N then stepping back; render tests for the stale banner, the correction badge and the timeline marks. The Playwright smoke test is in section 8.7.

## 10. Scenario library
A scenario is one YAML file that scripts a chat. The same file drives the simulator tests, mock and live demo runs, and the router evals.

### 10.1 Format
Validate with a pydantic schema in scenarios.py; an unknown field is an error.
```
name: worked_example
description: A slow request, a fast one, chatter, a follow-up, a fold-in, a stale answer refused, a late correction.
people: [Alice, Bob, Carol]
overrides: {KEEP_ALIVE_S: 60}            # config overrides, all modes
live:                                     # extra settings for live runs
  router: live                            # live (default) or oracle
  overrides: {TOOL_LATENCY_SCALE: 2.0, SUBMIT_DELAY_S: 1.5}
messages:
  - {id: m1, at: 0.0, from: Alice, text: '@agent summarize this week''s BTC funding rates', expect: {kind: NEW}}
  - {id: m2, at: 1.0, from: Bob, text: '@agent what''s ETH trading at?', expect: {kind: NEW}}
  - {id: m3, at: 2.0, from: Carol, text: 'lol bob just open the app', expect: {kind: CHATTER}}
  - id: m4
    at: 4.0
    live_after: {event: tool_started, request: m1, nth: 1, delay: 0.5}
    from: Alice
    text: 'actually make it the last 30 days'
    expect: {kind: AMEND, target: m1}
  - {id: m5, at: 5.0, from: Bob, text: 'and the same for SOL', expect: {kind: FOLLOW_UP, target: m2}}
  - id: m6
    at: 14.0
    live_after: {event: answer_drafted, request: m1, nth: 1, delay: 0.0}
    from: Carol
    reply_to: m1
    text: 'include ETH too'
    expect: {kind: AMEND, target: m1}
  - id: m7
    at: 25.0
    live_after: {event: reply_posted, request: m1, nth: 1, delay: 4.0}
    from: Alice
    text: 'wait, hourly averages not daily'
    expect: {kind: AMEND, target: m1}
kills: []                                 # e.g. [{at: 3.0, request: m1}] kills the live agent of m1's thread
expect_failures: []                       # creating-message ids of requests allowed to fail (I11)
mock:
  router_latency: 0.0
  router_latency_by_message: {m6: 0.2}
  work:
    m1: {steps: [4.6, 4.6], refold_steps: [4.9]}
    m2: {steps: [2.0]}
    m5: {steps: [2.0]}
assertions:
  - {type: reply_order, order: [m2, m5, m1, m1]}
  - {type: verdict_count, request: m1, verdict: stale, count: 1}
  - {type: reply_kinds, request: m1, kinds: [answer, correction]}
  - {type: final_stamp, request: m1, message: m7}
  - {type: depends_on, request: m5, target: m2}
  - {type: agent_count, request: m5, count: 1}
  - {type: no_reply_to, message: m3}
  - {type: request_count, count: 3}
```

Field rules
- Requests are named by the id of their creating message (m1 is the request m1 created).
- at is seconds from the start, used by the simulator and by mock runs. In a live run, a message with live_after is instead sent delay seconds after the nth matching event; the match is on event type, request, and optionally tool. Messages without live_after use at in every mode.
- expect is the oracle label in mock mode and the expected label in router evals. It may carry confidence (default 1.0) to force the low-confidence default.
- live.router: oracle makes a live run use the scenario labels for classification while the agents stay real. Use it where the demo must be deterministic.
- kills entries may use live_after too.
- A second chat is declared with a top-level chats: [{id, messages, kills}] list in place of messages.
Expected simulator timeline for worked_example (seqs include replies, so versions are not consecutive):
| t (s) | Event | Seq |
| 0.0 | m1 creates R1 (version 1); A1 starts | 1 |
| 1.0 | m2 creates R2; A2 starts | 2 |
| 2.0 | m3 is chatter | 3 |
| 3.0 | Answer to R2 posted | 4 |
| 4.0 | m4 amends R1 to version 5; A1 folds it at 4.6 | 5 |
| 5.0 | m5 creates R3 in R2's thread; A2 wakes | 6 |
| 7.0 | Answer to R3 posted | 7 |
| 14.0 | m6 logged; classification takes 0.2 s | 8 |
| 14.1 | A1 submits R1 with stamp 5, barrier 8; waits for the router |  |
| 14.2 | m6 amends R1 to version 8; gate refuses: stamp 5, version 8 |  |
| 19.1 | Answer to R1 posted with stamp 8 | 9 |
| 25.0 | m7 amends R1 to version 10 | 10 |
| 29.9 | Correction to R1 posted with stamp 10 | 11 |
A test asserts these times to within 0.01 s. Tune the live overrides so the live run lasts 45 to 75 s and reliably shows a fold, a refusal and a correction.
Assertion types
| Type | Fields | Passes when |
| reply_order | order | Answers and corrections, in posting order, belong to these requests |
| reply_kinds | request, kinds | The request's replies have exactly these kinds, in order |
| reply_count | request, count | The request has this many replies of any kind |
| verdict_count | request, verdict, count | That many gate verdicts of that kind |
| final_stamp | request, message | The request's emitted equals that message's seq |
| status | request, status | The request ends with that status |
| request_count | count | The chat created this many requests |
| no_reply_to | message | The message created no request and nothing replies to it |
| depends_on | request, target | The dependency is as stated |
| agent_count | request, count | That many distinct agents served the request's thread |
| restarts | request, count | The request's restarts equals count |
| flag | request, low_confidence | The flag has that value |
| fold_count | request, min | At least that many agent_folded events |
| max_working | max | Never more than that many agents working at once |
| start_order | order | request_started first occurs in this order |
| speedup_vs_serial | min | Serial median time to first reply divided by concurrent is at least min |

### 10.2 Scenarios to ship
| Name | What it shows | Key assertions |
| worked_example | The canonical run | As in 10.1 |
| burst | 8 independent requests from 4 people within 2 s | speedup_vs_serial at least 3; replies in completion order |
| stale_race | One request; an amendment (with reply-to) sent as the answer is drafted (in the simulator: logged 0.1 s before submission, with 0.2 s of router latency); live settings: live.router: oracle, SUBMIT_DELAY_S: 1.5 | One stale verdict; one reply; final_stamp is the amendment |
| rapid_amendments | Three amendments inside 1 s, mid-work | One reply at the last stamp; no stale verdict needed |
| third_party_amend | Carol amends Alice's request by reply-to; Alice then contradicts Carol | final_stamp is Alice's last message; one reply |
| follow_up_chain | 'ETH price', 'same for SOL', 'and AVAX' | One agent; replies in order; dependencies chained |
| amend_parent_midflight | The parent is amended after its answer while its follow-up is in flight | Parent gets a correction before the follow-up's answer; follow-up's stamp is the amendment |
| cancel_midflight | 'never mind' by reply-to during work | Status cancelled; reply kinds [cancel_ack] |
| cancel_after_answer | Cancel after the answer, then a would-be amendment | Reply kinds [answer, cancel_ack]; the later message is not an amendment |
| late_correction | Amendment 5 s after the reply | Reply kinds [answer, correction] |
| follow_up_after_expiry | Follow-up after the agent retired (KEEP_ALIVE_S: 5) | agent_count 2; correct dependency; one reply each |
| chatter_heavy | 30 messages, 4 requests | request_count 4; 4 replies in total |
| agent_crash | The agent is killed mid-request | restarts 1; agent_count 2; one reply |
| overload | 30 requests, work-slot cap 4 | max_working 4; all answered; start_order is arrival order |
| ambiguous_default | A message labelled AMEND with confidence: 0.3 | A new follow-up request with low_confidence true; the target is unchanged |
| deadline | A scripted step longer than REQUEST_DEADLINE_S | Status failed; reply kinds [failure]; listed in expect_failures |

## 11. Build order and acceptance criteria
Build in ten milestones, each with an objective exit test. Do not start a milestone until the previous one passes. Commit at each milestone. A thin end-to-end slice of the UI comes early (milestone 5) so the demo is never the last thing to exist.
| # | Milestone | Done when |
| 1 | Events, reducer, store (emit, batch, @atomic), virtual loop | Reducer, rebuild, @atomic and determinism tests pass |
| 2 | Scenario schema, assertion types, invariant checker with negative tests | At least one hand-built bad trace per invariant is caught |
| 3 | Ingest, oracle router (NEW and CHATTER), sequencer, harness with MockBrain, supervisor spawn and idle retire, simulator runner | burst and chatter_heavy pass with zero violations |
| 4 | AMEND, FOLLOW_UP, CANCEL, dependencies, the barrier, work slots, deadlines, validation and the default | worked_example matches the timeline in 10.1; every scenario in 10.2 except agent_crash and follow_up_after_expiry passes; the race sweep passes |
| 5 | Thin slice: API, WebSocket, mock runs on the server, chat panel, timeline, board | Running worked_example in mock mode from the browser shows the chat, the timeline with one red cross, and the board |
| 6 | Crashes, kill endpoint, seeding, process recovery | agent_crash, follow_up_after_expiry, the harness kill tests and the recovery test pass |
| 7 | Fuzzer | make fuzz SEEDS=500 reports zero violations |
| 8 | Rules, LLMClassifier, LLMBrain, tools, stub-client tests | Stub tests pass; worked_example run live passes the checker; make eval-router produces evals/results.md |
| 9 | Remaining UI: stage strip, stale banner, agents and events tabs, transport, replay, metrics bar | make e2e passes |
| 10 | Recorded traces, README, WRITEUP | A fresh clone passes make setup && make test && make e2e, and make demo works with no key (mock and replay) |

### Definition of done
- make test and make e2e are green.
- make fuzz SEEDS=500 reports zero violations.
- Every scenario in 10.2 passes in the simulator.
- traces/ holds at least: worked_example.mock, worked_example.live, burst.mock, burst.serial, stale_race.live, agent_crash.mock.
- The checker passes on every committed trace (I5, I9 and I11 are skipped for live traces).
- The README results table and evals/results.md are generated from real runs, not typed by hand.
- With a key in .env, demo steps 1 to 4 in section 9.8 work as described.

### If time runs short
Cut in this order, and say so in the writeup: process recovery (keep agent-crash reseeding); the deadline and ambiguous_default scenarios; the events tab; the context-limit retirement. Never cut the checker, the race sweep, the fuzzer, the timeline or the stale banner.

## 12. README, writeup and stretch items
The repo ships two documents: a README for running and demoing it, and a WRITEUP that defends the design.

### README.md must contain
- What this is, in three sentences, and a screenshot of the app mid-run.
- Quick start: make setup, make demo, where to put ANTHROPIC_API_KEY.
- The demo script from section 9.8.
- Results: concurrent against serial latency per scenario, the fuzz summary, the router eval table.
- The repo map.

### WRITEUP.md must contain
- The contract from section 2, including the definitions of 'ordered' and 'coherent', and why each invariant is there.
- The architecture and the concurrency discipline, including why a stale answer cannot pass the gate.
- Each decision in this spec with a one-line reason: logical versions; the barrier definition of 'stale'; the non-destructive default; latest amendment wins; non-participants must address the agent; dependents bumped only in flight; whole replies with no streaming; one conversation per thread; requests in a thread worked serially.
- How the design relates to 'On the Nature of the Swarm'. Adopted: agents that persist and keep their context, so a follow-up or amendment goes to the agent that did the work; shared state (the board and the log) as the single source of truth; no root holding everyone's context. The router and sequencer are not a root because they hold no task context. Left out, and why: peer-to-peer coordination between agents, and agents spawning sub-agents, neither of which the contract needs.
- Known limits: the router is serial per chat, so a chat that outpaces the classifier delays replies through the barrier; one process; mock market data; requests in one thread are not parallel.
- Scaling path: partition chats across workers by chat_id; move the event log to a per-chat ordered stream; keep one sequencer per chat as its only writer.
- Anything this spec left open and how it was resolved.

### Stretch items (only after the definition of done is met)
- S1 Board reuse. Do this one first; it is the most likely to be asked about. Two read-only agent tools: board_search(query) returns labels and titles of recent requests in the chat, and board_get(label) returns a request's turns and latest answer. Add a scenario cross_thread_reuse (Dave: '@agent compare SOL with what you told Bob about ETH'). Reads cannot affect ordering, so no invariant changes.
- S2 Committing tools. A tool with a side effect, set_price_alert(asset, direction, price). Protocol: record decided_at = applied[req.id] before each brain call; if a fold happens at the step boundary and the action contains a committing call, discard the whole action with error results; immediately before executing, in an atomic block, require the request to be active with version == decided_at, and emit tool_commit_started; after executing, emit tool_committed with the result. The idempotency key is the sha256 of request id, tool name and all arguments. A key that has a result returns it; a key that started without finishing returns an 'unknown outcome' error. Add the invariant: at most one commit per key, and only at a matching version.
- S3 Clarifying questions. On low confidence between two readings, the router posts a question that replies to the ambiguous message and holds it as awaiting clarification. The sender's next reply resolves it; after 60 s the non-destructive default applies.
- S4 Sub-agents. A delegate(task) tool that runs a one-shot child brain inside the parent's step. Children are not on the board, receive no wake-ups and never call the sequencer.
- S5 Merge. A router operation that cancels a wrongly created request and applies its text as an amendment to the intended one, triggered by a reply such as 'no, I meant change the first one'.