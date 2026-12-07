"""Engine and router worker: the public surface, defaults on failure, restart safety."""
from __future__ import annotations

import asyncio

import pytest

from chorus import events as ev
from chorus.ingest import BadMessage
from chorus.router.classifier import Decision, Kind
from chorus.sim import invariants
from tests.helpers import with_engine


def test_mock_chat_with_typed_messages():
    """The default factories: heuristic classifier and MockBrain with the default script."""

    async def body(engine):
        q: asyncio.Queue = asyncio.Queue()
        stop = engine.subscribe(q.put_nowait)
        rt = engine.create_chat(overrides={"KEEP_ALIVE_S": 30}, mode="mock", scenario=None)
        assert rt.chat_id == "chat1" and engine.chat("chat1") is rt and rt.settings.KEEP_ALIVE_S == 30
        assert engine.settings.KEEP_ALIVE_S == 120  # the override is per chat
        m = engine.post_message(rt.chat_id, "Alice", "@agent what's ETH at?")
        assert (m.seq, m.mentions_agent, m.sender) == (1, True, "Alice")
        engine.post_message(rt.chat_id, "Bob", "lol")
        await asyncio.sleep(1.0)
        engine.post_message(rt.chat_id, "Alice", "in EUR", reply_to=1)
        await asyncio.sleep(10.0)
        assert engine.is_quiescent() and rt.is_quiescent()
        rt.finish_run()
        stop()
        engine.post_message(rt.chat_id, "Bob", "after unsubscribe")
        await asyncio.sleep(0.1)
        got = []
        while not q.empty():
            got.append(q.get_nowait())
        return got, engine.events(rt.chat_id), engine.events(rt.chat_id, since=got[-1].eid)

    got, rows, later = with_engine(body)
    assert got[0].type == "run_started" and got[0].payload.mode == "mock"
    assert got[0].payload.config["KEEP_ALIVE_S"] == 30 and "ANTHROPIC_API_KEY" not in got[0].payload.config
    assert [e.eid for e in got] == list(range(1, len(got) + 1))
    assert [r["eid"] for r in rows[: len(got)]] == [e.eid for e in got]
    assert [ev.parse(r).model_dump() for r in rows[: len(got)]] == [e.model_dump() for e in got]
    assert [r["type"] for r in later] == ["message_logged", "message_classified"]
    kinds = [(e.payload.kind, e.payload.method) for e in got if e.type == "message_classified"]
    assert kinds == [("NEW", "heuristic"), ("CHATTER", "heuristic"), ("AMEND", "heuristic")]
    replies = [e.payload.message for e in got if e.type == "reply_posted"]
    assert [(m.reply_kind, m.version, m.t) for m in replies] == [("answer", 3, 3.0)]  # 2 s script + 1 s refold
    assert replies[0].text == "R1@3: @agent what's ETH at?|in EUR"
    assert invariants.check(got, "mock") == []


def test_bad_messages_are_rejected():
    async def body(engine):
        rt = engine.create_chat("c")
        with pytest.raises(BadMessage, match="reply_to 7"):
            rt.post_message("Alice", "hi", reply_to=7)
        with pytest.raises(BadMessage):
            rt.post_message("agent", "I am the agent")
        with pytest.raises(KeyError):
            engine.post_message("nope", "Alice", "hi")
        with pytest.raises(ValueError, match="already exists"):
            engine.create_chat("c")
        with pytest.raises(ValueError, match="':'"):
            engine.create_chat("a:b")
        with pytest.raises(ValueError, match="unknown settings"):
            engine.create_chat("d", overrides={"NOPE": 1})
        assert rt.state.next_seq == 1 and engine.events("c")[1:] == []
        assert engine.create_chat().chat_id == "chat1"

    with_engine(body)


class Failing:
    def __init__(self, how):
        self.how = how
        self.calls = 0

    async def classify(self, msg, cands, recent):
        self.calls += 1
        if self.how == "raise":
            raise RuntimeError("api down")
        if self.how == "hang":
            await asyncio.sleep(3600)
        if self.how == "garbage":
            return Decision(Kind.AMEND, "c:99", 0.9, "made up", "model")
        raise AssertionError


@pytest.mark.parametrize("how", ["raise", "hang", "garbage"])
def test_classifier_failure_ends_in_the_default(how):
    async def body(engine):
        events = []
        engine.subscribe(events.append)
        rt = engine.create_chat("c", classifier_factory=lambda rt: Failing(how))
        rt.post_message("Alice", "@agent btc funding")  # default: @agent -> NEW, flagged
        rt.post_message("Bob", "lol")  # default: CHATTER
        rt.post_message("Alice", "also eth")  # default: her one open request -> FOLLOW_UP, flagged
        await asyncio.sleep(60.0)
        rt.finish_run()
        return events, rt.state

    events, state = with_engine(body)
    cls = [e.payload for e in events if e.type == "message_classified"]
    assert [(c.kind, c.method) for c in cls] == [("NEW", "default"), ("CHATTER", "default"), ("FOLLOW_UP", "default")]
    if how == "hang":
        assert [c.latency_ms for c in cls] == [8000.0, 8000.0, 8000.0]  # ROUTER_TIMEOUT_S each, in order
    r1, r2 = state.requests["c:1"], state.requests["c:3"]
    assert (r1.low_confidence, r1.default_reading) == (True, "treated as a new request")
    assert (r2.low_confidence, r2.default_reading, r2.depends_on) == (True, "treated as a follow-up to R1", "c:1")
    assert r1.settled and r2.settled
    assert invariants.check(events, "mock") == []
    folds = [e for e in events if e.type == "agent_folded"]
    assert len(folds) == 2


def test_rules_run_first_when_enabled():
    async def body(engine):
        events = []
        engine.subscribe(events.append)
        clf = Failing("raise")
        rt = engine.create_chat("c", mode="live", classifier_factory=lambda rt: clf)
        assert rt.rules_enabled
        rt.post_message("Alice", "@agent btc funding")  # R3
        rt.post_message("Bob", "lol")  # no rule: the classifier (failing here) -> default CHATTER
        await asyncio.sleep(0.5)
        rt.post_message("Alice", "never mind", reply_to=1)  # R2
        await asyncio.sleep(0.5)
        return events, clf.calls

    events, calls = with_engine(body)
    cls = [(e.payload.kind, e.payload.method, e.payload.reason[:2]) for e in events if e.type == "message_classified"]
    assert cls[0] == ("NEW", "rule", "R3") and cls[2] == ("CANCEL", "rule", "R2")
    assert cls[1][:2] == ("CHATTER", "default")
    assert calls == 1


def test_router_worker_is_restarted_and_unrouted_messages_requeued():
    async def body(engine):
        events = []
        engine.subscribe(events.append)
        rt = engine.create_chat("c", classifier_factory=lambda rt: Failing("hang"))
        rt.post_message("Alice", "@agent one")
        rt.post_message("Bob", "@agent two")
        await asyncio.sleep(1.0)  # the worker is inside the classifier call for message 1
        first = rt.router_task
        first.cancel()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert rt.router_task is not first and not rt.router_task.done()
        await asyncio.sleep(30.0)
        return events, rt.state

    events, state = with_engine(body)
    assert [e.payload.seq for e in events if e.type == "message_classified"] == [1, 2]
    assert list(state.requests) == ["c:1", "c:2"] and state.routed_seq == 2


def test_apply_is_idempotent_per_message():
    async def body(engine):
        rt = engine.create_chat("c")
        m = rt.post_message("Alice", "@agent one")
        await asyncio.sleep(0.1)
        rt.router.apply(m, Decision(Kind.NEW, None, 1.0, "replay", "oracle"))  # a crash-and-replay of the same seq
        rt.router_queue.put_nowait(1)
        await asyncio.sleep(5.0)
        return rt.state, engine.events("c")

    state, rows = with_engine(body)
    assert list(state.requests) == ["c:1"]
    assert sum(1 for r in rows if r["type"] == "message_classified") == 1
    assert sum(1 for r in rows if r["type"] == "agent_spawned") == 1


def test_validation_uses_the_board_as_it_is_after_the_classifier_returns():
    """The target fails while the classifier is thinking: an AMEND must not touch it."""

    class SlowAmend:
        async def classify(self, msg, cands, recent):
            if msg.seq == 1:
                return Decision(Kind.NEW, None, 1.0, "", "oracle")
            await asyncio.sleep(2.0)
            return Decision(Kind.AMEND, "c:1", 1.0, "", "oracle")

    async def body(engine):
        events = []
        engine.subscribe(events.append)
        rt = engine.create_chat("c", classifier_factory=lambda rt: SlowAmend())
        rt.post_message("Alice", "@agent one")
        await asyncio.sleep(0.1)
        rt.post_message("Bob", "change it", reply_to=1)
        await asyncio.sleep(1.0)
        rt.supervisor.fail("c:1", "boom")
        await asyncio.sleep(5.0)
        return events, rt.state

    events, state = with_engine(body)
    last = [e.payload for e in events if e.type == "message_classified"][-1]
    assert (last.kind, last.method) == ("CHATTER", "default")
    assert state.requests["c:1"].version == 1 and not any(e.type == "request_amended" for e in events)
    assert invariants.check(events, "live") == []


def test_shutdown_records_no_crashes():
    async def body(engine):
        events = []
        engine.subscribe(events.append)
        rt = engine.create_chat("c")
        rt.post_message("Alice", "@agent one")
        await asyncio.sleep(1.0)
        await rt.stop()
        return events, rt.tasks()

    events, tasks = with_engine(body)
    assert not any(e.type in ("agent_crashed", "request_restarted") for e in events)
    assert all(t.done() for t in tasks)


async def test_simulator_can_be_called_from_a_server_through_a_worker_thread():
    """GET /api/scenarios needs serial and concurrent baselines at startup. The simulator runs
    its own virtual loop, so a server calls it with asyncio.to_thread."""
    from chorus.scenarios import load_scenario
    from chorus.sim import metrics

    serial, concurrent = await asyncio.to_thread(metrics.baselines, load_scenario("burst"))
    assert serial.median_first_reply_s > 3 * concurrent.median_first_reply_s


async def test_engine_runs_on_the_real_clock_too():
    """The same engine on an ordinary event loop (the server's): only the clock differs."""
    from chorus.agents.mock_brain import MockBrain, Script
    from chorus.config import sim_settings
    from chorus.engine import Engine

    engine = Engine(
        sim_settings(), mode="mock", db_path=":memory:",
        brain_factory=lambda rt, a: MockBrain(rt.state, lambda rid: Script(steps=[0.05]), name=a.id),
    )
    events: list = []
    engine.subscribe(events.append)
    rt = engine.create_chat()
    rt.post_message("Alice", "@agent quick one")
    for _ in range(200):
        await asyncio.sleep(0.01)
        if rt.state.requests and rt.is_quiescent():
            break
    rt.finish_run()
    await engine.shutdown()
    assert [e.payload.kind for e in events if e.type == "reply_posted"] == ["answer"]
    assert invariants.check(events, "mock") == []
    assert 0.04 <= events[-1].t < 2.0
