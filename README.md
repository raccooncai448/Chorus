# Chorus

Chorus is an assistant for a busy group chat that works on many requests at once. Each
conversation thread gets its own worker agent, so threads run side by side, while every reply
passes through a single gate that keeps the chat's answers ordered and refuses any answer written
against an out-of-date version of its request. A request can be amended, extended or cancelled
while it is being worked on, and the chat sees one answer that reflects the change.

**[Demo video (Loom)](https://www.loom.com/share/c677fcd9fff5441fa3d212c5abd9793d)** · **[System design diagram (Excalidraw)](https://excalidraw.com/#json=ZbJJjHwTA5yZcYaD95twu,Xgjqvx-wP4wat3CjD_bkmQ)** · **[Design writeup](WRITEUP.md)**

[![Watch the demo on Loom](https://cdn.loom.com/sessions/thumbnails/c677fcd9fff5441fa3d212c5abd9793d-3dcb99622a01c539.gif)](https://www.loom.com/share/c677fcd9fff5441fa3d212c5abd9793d)

![50 requests sent in one second: one lane per agent, all working at once](docs/images/lanes-parallel.png)
*50 requests sent within a second. One lane per agent: grey is waiting to be routed, blue is thinking, amber is running a tool, the green dot is the answer being posted.*

The design argument, what is proven versus only tested, and the limits are in
[WRITEUP.md](WRITEUP.md).

## Setup

You need [uv](https://docs.astral.sh/uv/) (it installs Python 3.11+ for you), Node 20+ and `make`.

```bash
git clone <this repo> && cd Chorus
make setup              # Python and web dependencies
cp .env.example .env    # then add your keys (see below)
make demo               # builds the web app and serves it at http://localhost:8000
```

| Key in `.env` | Needed for |
| --- | --- |
| `ANTHROPIC_API_KEY` | Live mode: the router, the agents, the simulated co-workers and "Play trace". Without it the app still starts, in mock mode with scripted agents. |
| `MASSIVE_API_KEY` | Optional. Real market data ([Massive](https://massive.com), formerly Polygon.io) for the tools the agents write. Without it those tools report that no key is set. |

To check the install without any key: `make quick` (about 3 seconds, offline).

## Try it

Open http://localhost:8000. It is a Slack-style channel; you are "User" and the assistant is
`@Chorus`. Open the **Activity** panel (top right) and pick a trace from **Play trace**. A trace
posts scripted messages into a fresh live chat with the input locked, so you can just watch.

| Trace | What happens | What to look for |
| --- | --- | --- |
| `test_parallel` | Ten traders send 50 timer requests in about a second. | 50 lanes in Activity → Lanes, all working at once, answers finishing in a wave. Starts 50 agents, so it costs real money. |
| `test_tool_preemption` | Alice starts a one-minute tool, then ten seconds in says to stop. | The tool is stopped at once, and one answer accounts for the change. |
| `test_basic_preemption` | A long strategy job is redirected from BTC to ETH mid-flight. | One answer, for ETH. No stale BTC answer. |
| `test_non_thread` | A thread about ETH and BTC; later Dave asks from the channel to add SOL to "that analysis". | Dave's message is routed to the old thread's agent; the reply lands under his message. |
| `test_agent_communication` | A third person asks Chorus to compare two unrelated threads. | The agent reads the other requests from the shared board. |

You can also type freely. Reply in a thread to stay with that request. The **Co-workers** control
(Off / Low / High) adds simulated colleagues whose messages go through the router like anyone's;
High spends continuously.

## How it works

```
 people's messages
        |
     ingest          gives each message the next seq number, logs it
        |
     router          one per chat, in seq order: NEW / AMEND / FOLLOW_UP / CANCEL / CHATTER
        |            (a few rules, otherwise a Claude Haiku call; a burst is classified in one call)
        v
  +-----------+-----------+
  | agent A1  | agent A2  | ...   one agent per thread; threads run concurrently,
  | thread 1  | thread 2  |       requests inside a thread run one after another
  +-----------+-----------+
        |  submit_answer, stamped with the request version it was written against
        v
    sequencer        the only component that posts: waits until the router has caught up,
        |            then posts, or refuses a stale answer and tells the agent to redo it
        v
   the chat

  supervisor: spawns and retires agents, restarts crashed ones, enforces deadlines
  event log:  every state change is one event in an append-only SQLite table
```

- A request's **version** is the seq of the latest message that created or amended it. An answer
  is posted only if it was written against the current version.
- When a request is amended or cancelled while its agent's tools are running, the tools are
  stopped at once and the agent continues from the change.
- Agents start with no tools for market data. They write Python tools into a toolbox shared by
  the chat; that code runs in a sandboxed subprocess. Agents can also read other requests from
  the board and delegate to sub-agents.
- The same engine runs in a deterministic simulator (virtual clock, scripted agents), which is
  where the ordering invariants are checked.

## Checks

| Command | Does |
| --- | --- |
| `make quick` | Unit tests and all 16 scenarios in the simulator, offline, about 3 s |
| `make test` | Lint, types, the whole Python suite and the web tests |
| `make fuzz SEEDS=300` | Random scenarios through the invariant checker |
| `make sim SCENARIO=worked_example` | One scenario: transcript, gate verdicts, metrics |
| `make e2e` | Browser smoke test against a mock server (installs Chromium on first run) |
| `make eval-router` | 68 routing cases against the real classifier. Calls the paid API |

`make dev` runs the backend with reload on :8000 and Vite on :5173.

## Results

Live figures are from runs on 2026-12-07.

| | Result |
| --- | --- |
| 50 requests in one second (`test_parallel`) | All routed in 11.7 s, 50 agents working at once, last answer at 34.8 s, no failures. Routed one message at a time it was 42.9 s and 63.6 s. |
| Stop during a 60 s tool | Tool stopped 11 to 12 s in; one answer |
| Amend while working | One answer with the change folded in; no stale answer |
| Amend after the answer | A correction under the original answer |
| Router evaluation | 66 of 68 correct, 0 destructive errors ([evals/results.md](evals/results.md)) |
| Tests | 568 Python tests and 99 web tests pass; lint and types clean |
| Fuzzer | 300 seeds, 0 invariant violations |

## Repository map

| Path | Holds |
| --- | --- |
| `src/chorus/` | Engine, event store, sequencer, supervisor, co-workers, traces (`demos.py`), CLI |
| `src/chorus/router/` | Rules, the Claude classifier and its prompt, batch classification |
| `src/chorus/agents/` | Agent loop and tool preemption, toolbox, sandbox, market-data client, sub-agents |
| `src/chorus/sim/` | Simulator, invariant checker, fuzzer |
| `src/chorus/api/` | FastAPI server and WebSocket feed |
| `web/` | React chat app; the lanes view is in `web/src/user/lanes/` |
| `scenarios/`, `traces/`, `evals/` | Simulator scenarios, recorded runs, routing cases and results |
| `tests/` | `unit/`, `sim/`, `api/`, `sandbox/` |
| `docs/` | The original build spec (`SPEC.md`, kept as history) and working notes |

## Known limits

The reasoning is in [WRITEUP.md](WRITEUP.md#9-limits-and-what-to-do-next).

- The invariant checker covers the engine as the simulator runs it. Tool preemption, batch
  classification, the toolbox and sandbox, delegation and co-workers are covered by unit tests
  and the live traces, not by the checker.
- Routing is a prompt plus a few rules, and a misrouted message has no undo.
- The sandbox is a kernel-level boundary only on macOS; elsewhere it is a restricted subprocess.
- Preemption stops tools, not model calls.
- One process, one SQLite file. By default 8 threads per chat are worked at once.
- Market data: US stocks are real time; crypto is end-of-day and rate-limited.
