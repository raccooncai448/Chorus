"""ScenarioPlayer on the real clock (spec 10.1): `at` in mock runs, `live_after` in live runs."""
from __future__ import annotations

import pytest

from chorus.config import sim_settings
from chorus.engine import Engine
from chorus.player import ScenarioPlayer
from chorus.scenarios import ScenarioPlayer as Exported
from chorus.scenarios import parse_scenario
from chorus.sim import invariants

SCENARIO = """
name: triggers
people: [Alice, Bob]
overrides: {KEEP_ALIVE_S: 30}
live:
  router: oracle
  overrides: {SUBMIT_DELAY_S: 0.2}
messages:
  - {id: m1, at: 0.0, from: Alice, text: '@agent summarize BTC funding', expect: {kind: NEW}}
  - {id: m2, at: 0.1, from: Bob, text: '@agent ETH price?', expect: {kind: NEW}}
  - id: m3
    at: 40.0
    live_after: {event: tool_started, request: m1, nth: 2, delay: 0.1}
    from: Alice
    text: 'make it 30 days'
    expect: {kind: AMEND, target: m1}
  - id: m4
    at: 50.0
    live_after: {event: answer_drafted, request: m1, nth: 1, delay: 0.0}
    from: Bob
    reply_to: m1
    text: 'include ETH too'
    expect: {kind: AMEND, target: m1}
  - id: m5
    at: 60.0
    live_after: {event: reply_posted, request: m1, nth: 1, delay: 0.15}
    from: Alice
    text: 'hourly, not daily'
    expect: {kind: AMEND, target: m1}
kills:
  - {at: 70.0, request: m2, live_after: {event: tool_started, request: m2, nth: 1, delay: 0.05}}
mock:
  work:
    m1: {steps: [0.2, 0.3], refold_steps: [0.2]}
    m2: {steps: [0.3]}
"""


async def play(scenario, **kwargs):
    engine = Engine(sim_settings(), mode="mock", db_path=":memory:")
    trace = []
    engine.subscribe(trace.append)
    player = ScenarioPlayer(engine, scenario, **kwargs)
    try:
        chats = player.start()
        assert trace[0].type == "run_started" and chats[0].chat_id == player.chat_id
        reason = await player.wait()
    finally:
        await engine.shutdown()
    return trace, player, reason


def first(trace, type_, pred=lambda e: True, nth=1):
    hits = [e for e in trace if e.type == type_ and pred(e)]
    return hits[nth - 1]


def test_exported_from_scenarios_module():
    assert Exported is ScenarioPlayer


async def test_live_after_sends_after_the_nth_matching_event():
    scenario = parse_scenario(SCENARIO)
    trace, player, reason = await play(scenario, mode="live")  # no LiveKit: scripted brains, oracle labels
    assert reason == "quiescent" and trace[-1].type == "run_finished"
    b = player.bindings[player.chat_id]
    r1, r2 = b.request_id("m1"), b.request_id("m2")
    started = trace[0]
    assert started.payload.mode == "live" and started.payload.config["SUBMIT_DELAY_S"] == 0.2
    assert started.payload.config["KEEP_ALIVE_S"] == 30

    def logged(mid):
        return first(trace, "message_logged", lambda e: e.payload.message.seq == b.seq_of(mid))

    # m3: 0.1 s after the second tool_started of m1's request, not at t=40
    tool2 = first(trace, "tool_started", lambda e: e.payload.request_id == r1, nth=2)
    assert tool2.eid < logged("m3").eid and logged("m3").t - tool2.t == pytest.approx(0.1, abs=0.08)
    # m4: as the answer is drafted; the submit delay lets it land first, so the gate refuses
    drafted = first(trace, "answer_drafted", lambda e: e.payload.request_id == r1)
    assert logged("m4").t - drafted.t == pytest.approx(0.0, abs=0.05)
    verdicts = [e.payload.verdict for e in trace if e.type == "gate_verdict" and e.payload.request_id == r1]
    assert verdicts[0] == "stale" and verdicts.count("stale") == 1
    # m5: 0.15 s after the first reply to m1, so it is a correction
    posted = first(trace, "reply_posted", lambda e: e.payload.message.request_id == r1)
    assert logged("m5").t - posted.t == pytest.approx(0.15, abs=0.08)
    kinds = [e.payload.kind for e in trace if e.type == "reply_posted" and e.payload.message.request_id == r1]
    assert kinds == ["answer", "correction"]
    # the kill: 0.05 s after m2's first tool call; a seeded replacement answers once
    crashed = first(trace, "agent_crashed")
    tool_m2 = first(trace, "tool_started", lambda e: e.payload.request_id == r2)
    assert crashed.t - tool_m2.t == pytest.approx(0.05, abs=0.08)
    assert sum(e.type == "reply_posted" and e.payload.message.request_id == r2 for e in trace) == 1
    assert trace[-1].t - started.t < 10.0, "a live_after message waited for its `at` time"
    assert invariants.check(trace, "live", scenario, player.bindings) == []


async def test_mock_mode_uses_at_divided_by_speed():
    scenario = parse_scenario(SCENARIO.replace("at: 40.0", "at: 1.0").replace("at: 50.0", "at: 2.0")
                              .replace("at: 60.0", "at: 4.0").replace("at: 70.0", "at: 6.0"))
    trace, player, reason = await play(scenario, mode="mock", speed=10.0)
    assert reason == "quiescent"
    t0 = trace[0].t
    times = [round(e.t - t0, 2) for e in trace if e.type == "message_logged"]
    assert times == pytest.approx([0.0, 0.01, 0.1, 0.2, 0.4], abs=0.05)
    assert trace[0].payload.mode == "mock" and trace[0].payload.config["SUBMIT_DELAY_S"] == 0  # live overrides unused
    tools = [e.payload.args["seconds"] for e in trace if e.type == "tool_started"]
    assert tools[0] == pytest.approx(0.02)  # step durations divided by the speed
    assert invariants.check(trace, "mock", scenario, player.bindings) == []


async def test_a_trigger_that_can_no_longer_fire_is_sent_at_quiescence():
    text = SCENARIO.replace("event: tool_started, request: m1, nth: 2", "event: tool_started, request: m1, nth: 9")
    scenario = parse_scenario(text.split("kills:")[0] + "mock:" + text.split("mock:")[1])
    trace, player, reason = await play(scenario, mode="live")
    assert reason == "quiescent"
    assert sum(e.type == "message_logged" for e in trace) == 5
    assert trace[-1].t - trace[0].t < 10.0
    assert invariants.check(trace, "live", scenario, player.bindings) == []


async def test_serial_and_overrides():
    scenario = parse_scenario(SCENARIO)
    engine = Engine(sim_settings(), mode="mock", db_path=":memory:")
    try:
        player = ScenarioPlayer(engine, scenario, mode="mock", speed=50, serial=True, overrides={"MAX_STEPS": 5})
        (rt,) = player.start()
        assert rt.settings.MAX_ACTIVE_THREADS_PER_CHAT == 1 and rt.settings.MAX_STEPS == 5
        player.cancel()
    finally:
        await engine.shutdown()
