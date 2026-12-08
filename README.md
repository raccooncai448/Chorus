# Chorus

Chorus is an assistant for a busy group chat that works on many requests at once. Each
conversation thread gets its own worker agent, so threads run side by side, while every reply
passes through a single gate that keeps the chat's answers ordered and refuses any answer written
against an out-of-date version of its request. A request can be amended, extended or cancelled
while it is being worked on, and the chat sees one answer that reflects the change, not a stale
one followed by an apology.

The argument for the design, what is proven and what is only tested, and the limits are in
[WRITEUP.md](WRITEUP.md). [SPEC.md](SPEC.md) is the original build spec and is kept as history;
where it disagrees with the code, the code is right.

## See it in 2 minutes

Requirements: [uv](https://docs.astral.sh/uv/), Node 20 or later, make. The tool sandbox is
strongest on macOS (see Known limits).

```
make setup               # uv sync, npm ci, Playwright browser
cp .env.example .env     # then set the keys below
make demo                # builds the web app and serves everything on http://localhost:8000
```

`.env` settings:

| Name | Needed for |
| --- | --- |
| `ANTHROPIC_API_KEY` | Live mode: the router (`claude-haiku-5-5`), the agents (`claude-sonnet-5-5`) and the simulated co-workers. Without it the chat runs in mock mode with scripted agents and "Play trace" is unavailable. |
| `MASSIVE_API_KEY` | Optional. Real market data for the tools the agents write. Without it those tools get a clear "no key" error and agents say so. |

`make dev` is the alternative for development: backend on :8000 with reload, Vite on :5173.
`uv run chorus serve` starts only the backend (and serves `web/dist` if it has been built).
The server starts from a fresh database each time unless `--recover` is given.

Open the page. It is a Slack-style channel; you are "User" and the assistant is `@Chorus`. Open
the **Activity** panel (one box per thread agent, the shared Toolbox with each tool's code, and
a Lanes tab with one live bar per agent), then use the **Play trace** dropdown. A trace posts scripted messages on a schedule into a fresh live chat
with the input locked, so you can watch without typing. Three to watch:

| Trace | What happens | What to look for |
| --- | --- | --- |
| `test_tool_preemption` | Alice asks for a tool call that waits one minute. Ten seconds into the wait she says to stop and asks how much longer it would have run. | The tool is stopped as soon as her second message is classified, not a minute later. One answer is posted, and it accounts for the change. |
| `test_parallel` | Ten traders send five timer requests each, 50 in about a second. | 50 agents in the Activity panel, all running timers at once; answers arrive as the timers finish, each under its own request. This one runs 50 Sonnet agents, so it costs real money. |
| `test_non_thread` | A four-message exchange in one thread about ETH and BTC drawdowns; then Dave, from the channel, asks to add SOL to "that analysis you did for Alice and Bob". | Dave's top-level message is routed back to the old thread's agent as a follow-up, and the reply is posted under Dave's message. |

The other two: `test_basic_preemption` (a long strategy job redirected from BTC to ETH ten
seconds in) and `test_agent_communication` (a third person asks Chorus to compare two unrelated
threads, which the agent does by reading the other requests from the board).

You can also type freely. Reply in a thread to stay with that thread's request; "also send to
channel" shows the reply in the channel too. The co-workers control (Off / Low / High) adds
simulated colleagues (Alice, Bob, Carol, Dave) whose messages go through the router like anyone's.
High spends continuously; see Costs below. Reset closes the chat and starts an empty one.

## How it works

```
 people's messages
        |
     ingest          gives each message the next seq number, logs it
        |
     router          one per chat, strictly in seq order: NEW / AMEND / FOLLOW_UP / CANCEL / CHATTER
        |            (a few rules, otherwise a Claude Haiku call; a burst is classified in one call)
        v
  +-----------+-----------+
  | agent A1  | agent A2  | ...   one agent per thread; threads run concurrently,
  | thread 1  | thread 2  |       requests inside a thread run one after another
  +-----------+-----------+
        |  submit_answer(request, text), stamped with the request version it was written against
        v
    sequencer        the only component that posts: waits until the router has caught up
        |            (barrier), then ok / stale / dropped / dep_unsettled / duplicate
        v
   the chat

  supervisor: spawns and retires agents, restarts a crashed agent from the board, enforces deadlines
  event log:  every state change is one event in an append-only SQLite table; state is a pure fold of it
```

- A **request** is one thing asked of Chorus. A **thread** is a root request plus its follow-ups.
  One agent serves a thread and keeps its context across the follow-ups.
- A request's **version** is the seq of the latest message that created or amended it. An answer
  carries the version its agent had read. The sequencer posts it only if that is still the current
  version, after every message that arrived before the submission has been routed. Otherwise the
  agent is told the request changed, reads the update and submits again.
- When a request is amended or cancelled while its agent's tools are running, the tools are
  stopped at once (live chats), and the agent continues from the change.
- Agents start with no market-data tools. They write Python tools into a toolbox shared by the
  whole chat; the code runs in a sandboxed subprocess whose only way out is a `market()` call
  served by the parent. Agents can also read other requests from the board and delegate sub-tasks
  to one-shot sub-agents.

The same engine runs in three modes. Only the clock, the classifier and the agent "brain" differ.

| Mode | Clock | Classifier | Agents | Used for |
| --- | --- | --- | --- | --- |
| Simulator | virtual | oracle (labels from the scenario) | scripted | the invariant checks, the fuzzer |
| Server, mock | real | simple heuristic | scripted | the chat UI without a key, `make e2e` |
| Server, live | real | rules + Claude Haiku 5.5 | Claude Sonnet 5.5 | the real thing |

## Running the checks

`make quick` is the fast loop: the unit tests plus every scenario in the simulator, offline, in
about three seconds.

| Command | Does |
| --- | --- |
| `make quick` | Unit tests and all 16 scenarios in the simulator (456 tests at the time of writing) |
| `make test` | ruff, mypy, the whole pytest suite (unit, simulator incl. race sweep, recovery and a 60-seed fuzz run, API, sandbox), vitest |
| `make e2e` | Builds the web app, starts a mock server on a free port, runs the Playwright smoke test |
| `make sim SCENARIO=worked_example` | One scenario in the simulator: transcript, gate verdicts, violations, metrics. `uv run chorus sim <name> --serial` gives the one-at-a-time baseline |
| `make fuzz SEEDS=500` | Random scenarios (amendments, cancels, follow-ups, agent crashes) through the invariant checker; non-zero exit and a replayable scenario on a violation |
| `make record SCENARIO=burst MODE=mock` | Runs a scenario on the server engine with the real clock, writes `traces/<scenario>.<tag>.jsonl` and checks it. `MODE=live` calls the paid API |
| `make eval-router` | Runs the 68 router cases against the real classifier and rewrites `evals/results.md`. Calls the paid API |
| `make types` | Regenerates the web app's event types from the pydantic models |

The scenarios are in `scenarios/*.yaml`; `worked_example` is the one to read first (a slow
request, a fast one, chatter, a follow-up, an amendment folded in, a stale answer refused, a
late correction).

## Results

Live figures are from runs on 2026-12-07. Simulator figures are deterministic and can be
regenerated.

### Concurrency (live)

`test_parallel`: 50 requests from 10 senders within one second, each a 10 to 20 second timer.

| | Routing all 50 | Timers running at once | First answer | Last answer | Failures |
| --- | ---: | ---: | ---: | ---: | ---: |
| Burst classified in batches of up to ten | 11.7 s | 50 | 17.2 s | 34.8 s | 0 |
| Classified strictly one at a time | 42.9 s | at most 21 | 42.9 s | 63.6 s | 0 |

A single classification takes about 0.7 to 0.9 s (median 0.73 s over 49 calls); a batch of ten
takes 1.5 to 2.5 s. With one call per message the router, not the agents, was the bottleneck.

### Concurrency (simulator)

Median time to first reply in simulator seconds, with one work slot and with the default eight
(`uv run python scripts/results_table.py` prints all 16 scenarios).

| Scenario | Requests | Serial | Concurrent | Speed-up |
| --- | ---: | ---: | ---: | ---: |
| burst | 8 | 13.62 | 2.75 | 5.0x |
| overload | 30 | 27.80 | 6.35 | 4.4x |
| worked_example | 3 | 19.10 | 2.00 | 9.6x |

### Changes mid-flight (live)

| Case | Observed |
| --- | --- |
| Amend while the agent is working | One answer with the change folded in; no stale answer posted |
| Follow-up while the agent is working | Queued on the same agent, answered after the first |
| Amend after the answer | A correction, posted as a reply to the answer |
| Cancel while working | "Cancelled." and no answer |
| Stop during a 60 s wait tool (`test_tool_preemption`) | Tool stopped 11 to 12 s in; Chorus answered that about 48 s remained |
| Amend while a deliberately slow tool runs | Tool stopped the instant the amendment was classified, re-run 1.6 s later, answer about 5 s after the amendment |

### Verification

| Check | Result |
| --- | --- |
| `make quick` | 456 tests pass in about 3 s: 372 unit tests and the 16 scenarios in the simulator, each checked against invariants I1 to I12 and L1 and its own assertions |
| Race sweep (in `make test`) | An amendment swept across the agent's submission in 5 ms steps at three router latencies, 243 runs; two further tests show the sweep fails if the gate's version check or the barrier is removed |

Last full run (2026-12-07): `pytest` 568 passed in 17 s (unit 372, simulator 153, API 24, sandbox 19); `ruff` and `mypy` clean; `chorus fuzz --seeds 300` found 0 invariant violations over about 102,000 events and 3,610 requests (15 stale drafts refused at the gate, 77 injected agent crashes); all 16 scenarios run in the simulator with no violations.

### Router

From [evals/results.md](evals/results.md): 66 of 68 cases correct, 0 destructive errors (a wrongly
applied AMEND or CANCEL). The set is small, single-message only (it does not exercise batch
classification), and half of it is derived from the scenarios the prompt's examples come from, so
it is partly in-sample.

## Repository map

| Path | Holds |
| --- | --- |
| `src/chorus/events.py`, `state.py`, `store.py` | Event models, the pure reducer and the board, the SQLite event store and `@atomic` |
| `src/chorus/engine.py`, `ingest.py`, `sequencer.py`, `supervisor.py`, `limits.py`, `config.py` | The engine, its components, work slots, settings |
| `src/chorus/router/` | Rules, validation and the non-destructive default, the Claude classifier and its prompts, the router worker with batch classification |
| `src/chorus/agents/` | The agent harness (loop, folding, tool preemption), scripted and Claude brains, built-in tools, the shared toolbox, the sandbox, the Massive market-data client, sub-agents |
| `src/chorus/sim/` | Virtual-time runner, invariant checker, scenario assertions, metrics, fuzzer |
| `src/chorus/api/`, `live.py`, `coworkers.py`, `demos.py` | FastAPI server and WebSocket feed, live-model wiring, simulated co-workers, the scripted live traces |
| `src/chorus/cli.py`, `player.py`, `evals.py`, `scenarios.py` | The `chorus` CLI (`serve`, `sim`, `fuzz`, `record`, `eval-router`, `export-schema`), the scenario player used by `record`, router evals, the scenario format |
| `scenarios/` | 16 YAML scenarios used by the tests, the simulator and the evals |
| `traces/` | Six recorded runs of scenarios (four mock, two live); the test suite runs the invariant checker over each |
| `evals/` | Router eval cases and the latest results |
| `tests/` | `unit/`, `sim/`, `api/`, `sandbox/` |
| `web/` | Vite, React and Tailwind chat app (`web/src/user`); Playwright smoke test in `web/e2e/` |
| `docs/notes/` | Working notes, including what the market-data plan allows (`NOTES-massive.md`) |

## Costs

In a live chat every message not settled by a rule is one Haiku call (several waiting messages
share one call). Each request is a Sonnet agent loop of up to 12 steps (the count restarts when the request changes).
Co-workers at High post on their own until 40 messages have gone by without one from a real
person. `test_parallel` starts 50 Sonnet agents.

## Known limits

Short version; the reasoning is in [WRITEUP.md](WRITEUP.md#9-limits-and-what-to-do-next).

- The invariants are checked on what the simulator runs: the engine with scripted agents and an
  oracle classifier. Tool preemption, batch classification, the toolbox and sandbox, delegation,
  board reads and co-workers are covered by unit tests with stubbed model clients and by the live
  traces, not by the invariant checker.
- Routing is a prompt plus a few rules. A misrouted message has no undo.
- The sandbox is a kernel-level boundary only on macOS (`sandbox-exec`). Elsewhere agent-written
  code runs in a plain subprocess with code validation, restricted builtins, an empty environment
  and resource limits.
- Preemption stops tools, not model calls. A change that lands during a model call is picked up
  when the call returns.
- One process, one SQLite file, state in memory. By default at most 8 threads per chat are worked
  at once and at most 4 agent model calls run at a time; the rest queue.
- Market data: US stocks and ETFs are real time; crypto is end-of-day and limited to 5 requests a
  minute; there are no funding rates or open interest.
