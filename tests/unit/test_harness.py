"""Harness (spec 5.3, 8.6): wake-up clearing and retirement, retire racing a wake-up, kills
while queued, while holding a slot and mid-tool with no slot leaked, and the step paths."""
from __future__ import annotations

import asyncio

import pytest

from chorus.agents.brain import Abandon, Submit, ToolCall, ToolCalls, ToolResult
from chorus.router.classifier import Decision, Kind
from chorus.scenarios import parse_scenario
from chorus.sim import invariants, runner
from tests.helpers import one_request_scenario, with_engine


def run_clean(scenario, **kw):
    result = runner.run_scenario(scenario, **kw)
    violations = invariants.check(result.events, "sim", scenario, result.bindings)
    assert violations == [], "\n".join(str(v) for v in violations)
    assert result.finished_reason == "quiescent"
    return result


def of(result, type_):
    return [e for e in result.events if e.type == type_]


# ---- wake-ups and retirement ----


def test_idle_agent_suspends_and_later_retires():
    scenario = parse_scenario(
        {
            "name": "retire",
            "overrides": {"KEEP_ALIVE_S": 5},
            "messages": [
                {"id": "m1", "at": 0.0, "from": "Alice", "text": "@agent x", "expect": {"kind": "NEW"}},
                # Keeps the run going past the keep-alive, in another thread.
                {"id": "m2", "at": 20.0, "from": "Bob", "text": "@agent y", "expect": {"kind": "NEW"}},
            ],
            "mock": {"work": {"m1": {"steps": [2.0]}, "m2": {"steps": [1.0]}}},
        }
    )
    result = run_clean(scenario)
    a1 = [e for e in result.events if getattr(e.payload, "agent", None) is not None and e.payload.agent.id == "A1"]
    # Between going idle at 2.0 and retiring at 7.0 the agent emits nothing: it is suspended, not polling.
    assert [(e.type, e.payload.agent.phase, e.t) for e in a1 if e.t >= 2.0][-2:] == [
        ("agent_phase", "idle", 2.0),
        ("agent_retired", "retired", 7.0),
    ]
    idle = [e for e in a1 if e.type == "agent_phase" and e.payload.agent.phase == "idle"]
    assert len(idle) == 1 and idle[0].payload.agent.idle_since_t == 2.0
    retired = of(result, "agent_retired")[0]
    assert retired.payload.reason == "idle" and not retired.payload.agent.live
    assert result.slots_held == {"main": []}


def test_a_wake_up_with_nothing_to_do_does_not_reset_into_a_busy_loop():
    """A cancel of an answered request wakes the agent; it finds no work and suspends again."""
    scenario = parse_scenario(
        {
            "name": "wake_noop",
            "overrides": {"KEEP_ALIVE_S": 5},
            "messages": [
                {"id": "m1", "at": 0.0, "from": "Alice", "text": "@agent x", "expect": {"kind": "NEW"}},
                {"id": "m2", "at": 4.0, "from": "Alice", "reply_to": "m1", "text": "never mind", "expect": {"kind": "CANCEL", "target": "m1"}},
                {"id": "m3", "at": 30.0, "from": "Bob", "text": "lol", "expect": {"kind": "CHATTER"}},
            ],
            "mock": {"work": {"m1": {"steps": [2.0]}}},
        }
    )
    result = run_clean(scenario)
    assert len(of(result, "agent_woken")) == 1
    assert len(of(result, "agent_phase")) < 10
    assert [(e.t, e.payload.reason) for e in of(result, "agent_retired")] == [(9.0, "idle")]  # 5 s after the wake


@pytest.mark.parametrize("latency", [0.0, 0.002])
def test_retire_racing_a_wake_up(latency):
    """Sweep an amendment across the keep-alive expiry (answer at 2.0, KEEP_ALIVE_S 5: expiry
    at 7.0) in 1 ms steps. Whichever side wins, the amendment is answered exactly once."""
    woke = reseeded = 0
    for ms in range(6900, 7101):
        scenario = one_request_scenario(
            amend_at=ms / 1000.0, router_latency=latency, steps=[2.0], refold=[1.0], overrides={"KEEP_ALIVE_S": 5}
        )
        result = run_clean(scenario)
        replies = [(e.payload.kind, e.payload.message.version) for e in of(result, "reply_posted")]
        assert replies == [("answer", 1), ("correction", 3)], f"at {ms} ms: {replies}"
        spawned = of(result, "agent_spawned")
        retired_first = any(e.type == "agent_retired" and e.t <= 7.0 + 1e-9 for e in result.events)
        if len(spawned) == 1:
            woke += 1
            assert not retired_first
            assert len(of(result, "agent_woken")) == 1
        else:
            reseeded += 1
            assert len(spawned) == 2 and spawned[1].payload.seeded and retired_first
        assert result.slots_held == {"main": []}
    assert woke >= 90 and reseeded >= 90


def test_context_limit_retires_at_the_next_idle_point():
    class Hungry:
        def __init__(self, inner):
            self.inner = inner

        async def next_action(self, convo):
            convo.input_tokens = 70000
            return await self.inner.next_action(convo)

    async def body(engine):
        events = []
        engine.subscribe(events.append)
        default = engine.brain_factory
        rt = engine.create_chat("c", brain_factory=lambda rt, a: Hungry(default(rt, a)))
        rt.post_message("Alice", "@agent x")
        await asyncio.sleep(3.0)
        return events, list(rt.slots.holders), rt.state

    events, held, state = with_engine(body)
    retired = [e for e in events if e.type == "agent_retired"]
    assert len(retired) == 1 and retired[0].payload.reason == "context" and retired[0].t == 2.0
    assert retired[0].payload.agent.input_tokens == 70000
    assert held == [] and state.threads["c:1"] is None
    assert not any(e.type == "agent_crashed" for e in events)


# ---- kills ----


def two_requests(cap, kill_at, kill="m2", steps1=None, extra=None):
    messages = [
        {"id": "m1", "at": 0.0, "from": "Alice", "text": "@agent one", "expect": {"kind": "NEW"}},
        {"id": "m2", "at": 0.5, "from": "Bob", "text": "@agent two", "expect": {"kind": "NEW"}},
    ] + (extra or [])
    return parse_scenario(
        {
            "name": "kill",
            "overrides": {"MAX_ACTIVE_THREADS_PER_CHAT": cap},
            "messages": messages,
            "kills": [{"at": kill_at, "request": kill}],
            "mock": {"work": {"m1": {"steps": steps1 or [3.0]}, "m2": {"steps": [2.0]}}},
        }
    )


def test_kill_while_queued_for_a_slot():
    result = run_clean(two_requests(cap=1, kill_at=1.0))
    crashed = of(result, "agent_crashed")
    assert len(crashed) == 1 and crashed[0].payload.agent.id == "A2" and crashed[0].payload.error == "killed"
    assert crashed[0].payload.agent.phase == "crashed"
    # The request had not started: nothing to restart from, but it is unsettled, so it is reseeded.
    assert [e.payload.agent.id for e in of(result, "agent_spawned")] == ["A1", "A2", "A3"]
    assert [(e.payload.message.request_id, e.t) for e in of(result, "reply_posted")] == [("main:1", 3.0), ("main:2", 5.0)]
    assert result.slots_held == {"main": []} and result.slots_waiting == {"main": []}


def test_kill_the_slot_holder_passes_the_slot_on():
    result = run_clean(two_requests(cap=1, kill_at=1.0, kill="m1"))
    assert of(result, "agent_crashed")[0].payload.agent.id == "A1"
    # A2 was waiting: it gets the slot at once; A1's replacement queues behind it.
    started = [(e.payload.request.id, e.payload.agent_id, e.t) for e in of(result, "request_started")]
    assert started == [("main:1", "A1", 0.0), ("main:2", "A2", 1.0), ("main:1", "A3", 3.0)]
    assert [e.payload.request.restarts for e in of(result, "request_restarted")] == [1]
    assert len(of(result, "reply_posted")) == 2
    assert result.slots_held == {"main": []} and result.slots_waiting == {"main": []}


def test_kill_mid_tool():
    result = run_clean(two_requests(cap=8, kill_at=1.0, kill="m1"))
    types = [e.type for e in result.events if e.actor == "agent:A1"]
    assert types.count("tool_started") == 1 and types.count("tool_finished") == 0  # cut off mid-tool
    replies = of(result, "reply_posted")
    assert [(e.payload.message.request_id, e.t) for e in replies] == [("main:2", 2.5), ("main:1", 4.0)]
    assert result.slots_held == {"main": []}


def test_kill_while_waiting_at_the_barrier():
    """The agent has submitted and is waiting for the router: it holds a slot and has an
    answer_submitted with no verdict. The replacement answers once."""
    extra = [{"id": "m3", "at": 2.9, "from": "Carol", "text": "lol", "expect": {"kind": "CHATTER"}}]
    scenario = two_requests(cap=1, kill_at=3.2, kill="m1", extra=extra)
    scenario.mock.router_latency_by_message["m3"] = 1.0
    result = run_clean(scenario)
    submitted = [e for e in of(result, "answer_submitted") if e.payload.request_id == "main:1"]
    verdicts = [e for e in of(result, "gate_verdict") if e.payload.request_id == "main:1"]
    assert len(submitted) == 2 and len(verdicts) == 1
    assert sum(1 for e in of(result, "reply_posted") if e.payload.message.request_id == "main:1") == 1
    assert result.slots_held == {"main": []} and result.slots_waiting == {"main": []}


def test_kill_an_idle_agent_spawns_nothing():
    result = run_clean(two_requests(cap=8, kill_at=6.0, kill="m1"))
    assert len(of(result, "agent_crashed")) == 1 and len(of(result, "agent_spawned")) == 2
    assert not of(result, "request_restarted")


def test_kill_before_the_task_first_runs():
    """A task cancelled before its first step never reaches its finally block; the done
    callback still records the crash and the thread is reseeded."""

    async def body(engine):
        events = []
        engine.subscribe(events.append)
        rt = engine.create_chat("c")
        rt.post_message("Alice", "@agent x")
        while "A1" not in rt.agents:
            await asyncio.sleep(0)
            if "A1" in rt.agents:
                break
        assert rt.kill_agent("A1")
        assert not rt.kill_agent("A9")
        await asyncio.sleep(5.0)
        return events, rt.state, list(rt.slots.holders)

    events, state, held = with_engine(body)
    assert [e.payload.agent.id for e in events if e.type == "agent_crashed"] == ["A1"]
    assert state.requests["c:1"].settled and held == []
    assert sum(1 for e in events if e.type == "reply_posted") == 1


def test_three_crashes_fail_the_request():
    scenario = parse_scenario(
        {
            "name": "crash_loop",
            "messages": [{"id": "m1", "at": 0.0, "from": "Alice", "text": "@agent x", "expect": {"kind": "NEW"}}],
            "kills": [{"at": 1.0, "request": "m1"}, {"at": 2.0, "request": "m1"}, {"at": 3.0, "request": "m1"}],
            "expect_failures": ["m1"],
            "mock": {"work": {"m1": {"steps": [5.0]}}},
        }
    )
    result = run_clean(scenario)
    assert [e.payload.request.restarts for e in of(result, "request_restarted")] == [1, 2]
    failed = of(result, "request_failed")
    assert len(failed) == 1 and failed[0].payload.reason == "the worker crashed repeatedly"
    assert [e.payload.kind for e in of(result, "reply_posted")] == ["failure"]
    assert len(of(result, "agent_spawned")) == 3  # no fourth agent for a failed request


def test_a_brain_exception_is_a_crash_and_the_replacement_finishes():
    class Flaky:
        calls = 0

        def __init__(self, inner):
            self.inner = inner

        async def next_action(self, convo):
            Flaky.calls += 1
            if Flaky.calls == 2:
                raise RuntimeError("model exploded")
            return await self.inner.next_action(convo)

    async def body(engine):
        events = []
        engine.subscribe(events.append)
        default = engine.brain_factory
        rt = engine.create_chat("c", brain_factory=lambda rt, a: Flaky(default(rt, a)))
        rt.post_message("Alice", "@agent x")
        await asyncio.sleep(10.0)
        rt.finish_run()
        return events, list(rt.slots.holders)

    events, held = with_engine(body)
    crashed = [e for e in events if e.type == "agent_crashed"]
    assert len(crashed) == 1 and "model exploded" in crashed[0].payload.error
    assert sum(1 for e in events if e.type == "reply_posted") == 1 and held == []
    assert invariants.check(events, "sim") == []


# ---- step paths that MockBrain never takes ----


class Canned:
    """A brain that plays a fixed list of actions, then submits the canonical text."""

    def __init__(self, rt, actions):
        self.rt = rt
        self.actions = list(actions)
        self.seen = []

    async def next_action(self, convo):
        convo.flush()
        self.seen.append([b.get("text", b.get("content")) for b in convo.messages[-1]["content"]] if convo.messages else [])
        if self.actions:
            a = self.actions.pop(0)
            if isinstance(a, ToolCalls):
                convo.add_assistant([{"type": "tool_use", "id": c.id, "name": c.name, "input": c.args} for c in a.calls])
            elif isinstance(a, Submit) and a.tool_use_id:
                convo.add_assistant([{"type": "tool_use", "id": a.tool_use_id, "name": "submit_answer", "input": {}}])
            return a
        from chorus.agents.mock_brain import canonical

        return Submit(convo.current_label, canonical(self.rt.state, convo.current_request_id, convo.stamp))


def canned_run(actions, overrides=None, tool_runner=None, after=None):
    async def body(engine):
        events = []
        engine.subscribe(events.append)
        brains = []

        def factory(rt, agent):
            brains.append(Canned(rt, actions if not brains else []))
            return brains[-1]

        rt = engine.create_chat("c", brain_factory=factory, tool_runner=tool_runner)
        rt.post_message("Alice", "@agent x")
        if after is not None:
            await after(rt)
        await asyncio.sleep(30.0)
        return events, brains, rt.state, rt.agents.get("A1")

    return with_engine(body, overrides)


def test_wrong_label_gets_an_error_result_and_the_agent_carries_on():
    events, brains, state, _agent = canned_run([Submit("R9", "nope", tool_use_id="s1")])
    assert brains[0].seen[1] == ["You are working on R1. Submit that request."]
    assert state.requests["c:1"].emitted == 1
    assert sum(1 for e in events if e.type == "answer_drafted") == 1


def test_abandon_fails_the_request():
    _events, _brains, state, _ = canned_run([Abandon("refusal")])
    assert state.requests["c:1"].status == "failed"
    assert state.messages[2].text == "I couldn't complete this: refusal."


def test_step_limit_fails_the_request():
    noop = [ToolCalls([ToolCall(f"t{i}", "noop", {"seconds": 0.1})]) for i in range(10)]
    events, _brains, _state, _ = canned_run(noop, overrides={"MAX_STEPS": 3})
    failed = [e for e in events if e.type == "request_failed"]
    assert len(failed) == 1 and failed[0].payload.reason == "step limit reached"
    assert sum(1 for e in events if e.type == "tool_started") == 3


def test_tool_calls_run_concurrently_through_the_injected_runner():
    calls = []

    async def tool_runner(name, args, settings):
        calls.append((name, args))
        if name == "explode":
            raise ValueError("bad asset")
        await asyncio.sleep(args.get("s", 0.0) * settings.TOOL_LATENCY_SCALE)
        return ToolResult(f"{name} done", is_error=name == "get_nothing")

    action = ToolCalls([
        ToolCall("t1", "get_price", {"s": 0.4}), ToolCall("t2", "get_open_interest", {"s": 0.6}),
        ToolCall("t3", "get_nothing", {}), ToolCall("t4", "explode", {}), ToolCall("t5", "noop", {"seconds": 0.5}),
    ])
    events, brains, _state, _ = canned_run([action], tool_runner=tool_runner)
    assert [c[0] for c in calls] == ["get_price", "get_open_interest", "get_nothing", "explode"]  # noop is the harness's
    fin = {e.payload.tool: (e.payload.ms, e.payload.ok, e.t) for e in events if e.type == "tool_finished"}
    assert fin["get_price"][:2] == (400.0, True) and fin["get_open_interest"][:2] == (600.0, True)
    assert fin["get_nothing"][1] is False and fin["explode"][1] is False and fin["noop"][:2] == (500.0, True)
    answer = next(e for e in events if e.type == "reply_posted")
    assert answer.t == pytest.approx(0.6)  # the slowest call, not the sum
    assert brains[0].seen[1] == ["get_price done", "get_open_interest done", "get_nothing done", "Tool error: ValueError('bad asset')", "ok"]
    phases = [e.payload.agent for e in events if e.type == "agent_phase" and e.payload.agent.phase == "tool"]
    assert phases[0].current_tool == "get_price" and phases[0].current_request == "c:1"


def test_unknown_tool_without_a_runner_is_an_error_result():
    _events, brains, state, _ = canned_run([ToolCalls([ToolCall("t1", "get_price", {})])])
    assert brains[0].seen[1] == ["Unknown tool: get_price"]
    assert state.requests["c:1"].emitted == 1


def test_update_during_tool_calls_follows_their_results():
    async def amend_soon(rt):
        await asyncio.sleep(0.5)
        rt.post_message("Alice", "make it 30 days")  # the heuristic: sender's one open request -> AMEND

    acts = [ToolCalls([ToolCall("t1", "noop", {"seconds": 1.0})]), ToolCalls([ToolCall("t2", "noop", {"seconds": 1.0})])]
    events, brains, state, _agent = canned_run(acts, after=amend_soon)
    # The fold happens at the step boundary after the second action is returned; its tool
    # call still runs, and the update text is delivered after that call's result.
    assert brains[0].seen[2] == ["ok", "[R1, message 2, from Alice] make it 30 days"]
    folds = [(e.t, e.payload.from_version, e.payload.to_version) for e in events if e.type == "agent_folded"]
    assert folds == [(0.0, 0, 1), (1.0, 1, 2)]
    assert state.requests["c:1"].emitted == 2 and not any(e.type == "gate_verdict" and e.payload.verdict == "stale" for e in events)
    assert [e.payload.method for e in events if e.type == "message_classified"] == ["heuristic", "heuristic"]


def test_cancel_while_tool_calls_are_pending_closes_them():
    async def cancel_soon(rt):
        await asyncio.sleep(0.5)
        rt.router.apply(rt.post_message("Alice", "never mind"), Decision(Kind.CANCEL, "c:1", 1.0, "t", "oracle"))

    acts = [ToolCalls([ToolCall("t1", "noop", {"seconds": 1.0})]), ToolCalls([ToolCall("t2", "noop", {"seconds": 1.0})])]
    events, _brains, state, agent = canned_run(acts, after=cancel_soon)
    assert state.requests["c:1"].status == "cancelled"
    assert sum(1 for e in events if e.type == "tool_started") == 1  # the second call never ran
    agent.convo.flush()
    agent.convo.validate()
    last = agent.convo.messages[-1]["content"]
    assert last[0] == {"type": "tool_result", "tool_use_id": "t2", "content": "Interrupted: this request ended.", "is_error": True}
    assert last[-1]["text"] == "[R1 was cancelled]"
    assert state.agents["A1"].phase == "idle"


def test_preempt_an_amendment_stops_the_running_tool_and_is_folded_at_once():
    async def amend_soon(rt):
        await asyncio.sleep(0.5)
        rt.post_message("Alice", "make it 30 days")

    acts = [ToolCalls([ToolCall("t1", "noop", {"seconds": 3600.0})]), ToolCalls([ToolCall("t2", "noop", {"seconds": 1.0})])]
    events, brains, state, _agent = canned_run(acts, overrides={"PREEMPT_TOOLS": True}, after=amend_soon)
    # The hour-long call is stopped at 0.5 s, not waited for; the update follows its closing result.
    assert brains[0].seen[1] == [
        "Stopped after running for 0.5 s, before finishing: the request changed. Read the update and act on it.",
        "[R1, message 2, from Alice] make it 30 days",
    ]
    done = [(e.t, e.payload.tool, e.payload.ok) for e in events if e.type == "tool_finished"]
    assert done[0] == (0.5, "noop", False)
    assert state.requests["c:1"].emitted == 2 and all(e.t < 60 for e in events if e.type == "reply_posted")


def test_preempt_a_cancel_stops_the_running_tool():
    async def cancel_soon(rt):
        await asyncio.sleep(0.5)
        rt.router.apply(rt.post_message("Alice", "never mind"), Decision(Kind.CANCEL, "c:1", 1.0, "t", "oracle"))

    acts = [ToolCalls([ToolCall("t1", "noop", {"seconds": 3600.0})])]
    events, _brains, state, agent = canned_run(acts, overrides={"PREEMPT_TOOLS": True}, after=cancel_soon)
    assert state.requests["c:1"].status == "cancelled"
    assert [(e.t, e.payload.ok) for e in events if e.type == "tool_finished"] == [(0.5, False)]
    agent.convo.flush()
    agent.convo.validate()
    assert agent.convo.messages[-1]["content"][0]["content"] == "Stopped after running for 0.5 s: this request ended."
    assert state.agents["A1"].phase == "idle"


def test_preempt_a_follow_up_does_not_stop_the_running_tool():
    async def follow_soon(rt):
        await asyncio.sleep(0.5)
        rt.router.apply(rt.post_message("Alice", "and for SOL"), Decision(Kind.FOLLOW_UP, "c:1", 1.0, "t", "oracle"))

    acts = [ToolCalls([ToolCall("t1", "noop", {"seconds": 5.0})])]
    events, _brains, _state, _agent = canned_run(acts, overrides={"PREEMPT_TOOLS": True}, after=follow_soon)
    assert next((e.t, e.payload.ok) for e in events if e.type == "tool_finished") == (5.0, True)


# ---- the tool context (ctx) and the shared toolbox ----


def test_a_four_argument_runner_gets_the_context():
    from chorus.agents.tools import ToolContext

    seen = []

    async def tool_runner(name, args, settings, ctx):
        seen.append((name, ctx))
        return ToolResult("ok")

    calls = ToolCalls([
        ToolCall("t1", "delegate", {"task": "a"}), ToolCall("t2", "board_search", {"query": "x"}),
        ToolCall("t3", "delegate", {"task": "b"}),
    ])
    events, _brains, state, agent = canned_run([calls], tool_runner=tool_runner)
    ctxs = {n + str(i): c for i, (n, c) in enumerate(seen)}
    assert all(isinstance(c, ToolContext) for c in ctxs.values())
    assert [c.sub for _, c in seen] == [1, None, 2]  # a delegate's 1-based index among the step's delegates
    c = seen[0][1]
    assert (c.chat_id, c.request_id, c.request_label, c.agent_id, c.is_child) == ("c", "c:1", "R1", "A1", False)
    assert c.state is state and c.toolbox is agent.rt.toolbox and c.llm_permits is agent.rt.llm_permits
    assert c.runner is tool_runner and c.model == agent.rt.settings.AGENT_MODEL
    started = [e.payload for e in events if e.type == "tool_started"]
    assert [(p.tool, p.args) for p in started] == [("delegate", {"task": "a"}), ("board_search", {"query": "x"}), ("delegate", {"task": "b"})]


def test_the_context_emit_hook_logs_under_the_parent():
    async def tool_runner(name, args, settings, ctx):
        ctx.emit("tool_started", tool="price_stats", args={"symbol": "BTC", "_sub": ctx.sub})
        ctx.emit("tool_finished", tool="price_stats", ms=1.0, ok=True)
        return ToolResult("ok")

    events, _brains, _state, _ = canned_run([ToolCalls([ToolCall("t1", "delegate", {"task": "a"})])], tool_runner=tool_runner)
    tools = [(e.type, e.actor, e.payload.agent_id, e.payload.request_id, e.payload.tool) for e in events if e.type.startswith("tool_")]
    assert tools == [
        ("tool_started", "agent:A1", "A1", "c:1", "delegate"),
        ("tool_started", "agent:A1", "A1", "c:1", "price_stats"),
        ("tool_finished", "agent:A1", "A1", "c:1", "price_stats"),
        ("tool_finished", "agent:A1", "A1", "c:1", "delegate"),
    ]
    child = next(e for e in events if e.type == "tool_started" and e.payload.tool == "price_stats")
    assert child.payload.args == {"symbol": "BTC", "_sub": 1}
    from chorus.sim import invariants as inv

    assert [v for v in inv.check(events, "sim") if "tool" in str(v).lower()] == []


def test_the_real_runner_creates_and_lists_tools_per_chat_and_the_log_rebuilds_them():
    from chorus.agents.toolbox import Toolbox
    from chorus.agents.tools import run_tool

    code = "def run(args):\n    return 1\n"
    make = {"name": "price_stats", "description": "Stats.", "parameters": {"type": "object", "properties": {}}, "code": code}
    bad = {**make, "name": "broken_tool", "code": "import os"}
    step = ToolCalls([ToolCall("t1", "create_tool", make), ToolCall("t2", "create_tool", bad), ToolCall("t3", "list_tools", {})])

    async def body(engine):
        events = []
        engine.subscribe(events.append)
        rt = engine.create_chat("c", brain_factory=lambda rt, agent: Canned(rt, [step]), tool_runner=run_tool)
        other = engine.create_chat("d", tool_runner=run_tool)
        rt.post_message("Alice", "@agent x")
        await asyncio.sleep(30.0)
        return events, rt.toolbox, other.toolbox, engine.store.rows("c")

    events, box, other_box, rows = with_engine(body)
    assert list(box.tools) == ["price_stats"] and box.get("price_stats").author == "R1"
    assert len(other_box) == 0  # a toolbox belongs to one chat: a new chat starts blank
    fin = [(e.payload.tool, e.payload.ok) for e in events if e.type == "tool_finished"]
    assert fin == [("create_tool", True), ("create_tool", False), ("list_tools", True)]
    started = next(e for e in events if e.type == "tool_started")
    assert started.payload.args == make  # the event carries everything needed to rebuild the tool
    rebuilt = Toolbox().rebuild(rows, {"c:1": "R1"})
    assert rebuilt.listing() == box.listing()


def test_recovery_rebuilds_the_toolbox_from_the_log(tmp_path):
    from chorus.agents.tools import run_tool
    from chorus.clock import run_virtual
    from chorus.config import sim_settings
    from chorus.engine import Engine

    db = str(tmp_path / "t.db")
    code = "def run(args):\n    return 1\n"
    make = {"name": "price_stats", "description": "Stats.", "parameters": {"type": "object", "properties": {}}, "code": code}

    async def first():
        engine = Engine(sim_settings(), mode="sim", db_path=db)
        rt = engine.create_chat("c", brain_factory=lambda rt, agent: Canned(rt, [ToolCalls([ToolCall("t1", "create_tool", make)])]), tool_runner=run_tool)
        rt.post_message("Alice", "@agent x")
        await asyncio.sleep(30.0)
        listing = rt.toolbox.listing()
        await engine.shutdown()
        return listing

    async def second():
        engine = Engine(sim_settings(), mode="sim", db_path=db, recover=True)
        (rt,) = engine.recover_chats()
        listing = rt.toolbox.listing()
        await engine.shutdown()
        return listing

    before = run_virtual(first())
    assert [t["name"] for t in before] == ["price_stats"] and run_virtual(second()) == before
