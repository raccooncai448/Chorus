"""Sequencer: each gate verdict, the barrier wait, the cancel ack and the failure reply (spec 5.4)."""
from __future__ import annotations

import asyncio

from chorus.agents.mock_brain import MockBrain, Script
from chorus.router.classifier import Decision, Kind
from chorus.sim import invariants
from tests.helpers import with_engine


class Scripted:
    """A classifier driven by the message text: 'KIND[:target seq][~latency] ...'."""

    def __init__(self, rt):
        self.rt = rt

    async def classify(self, msg, cands, recent):
        head = msg.text.split()[0]
        latency = 0.0
        if "~" in head:
            head, lat = head.split("~")
            latency = float(lat)
        kind, _, target = head.partition(":")
        if latency:
            await asyncio.sleep(latency)
        return Decision(Kind(kind), f"{self.rt.chat_id}:{target}" if target else None, 1.0, "scripted", "oracle")


def slow_brain(rt, agent):
    return MockBrain(rt.state, lambda rid: Script(steps=[50.0], refold_steps=[50.0]), name=agent.id)


def chat(engine, **kw):
    events = []
    rt = engine.create_chat("c", classifier_factory=Scripted, brain_factory=slow_brain, **kw)
    engine.subscribe(events.append, "c")
    return rt, events


def verdicts(events):
    return [(e.payload.stamp, e.payload.version, e.payload.verdict) for e in events if e.type == "gate_verdict"]


def test_ok_then_duplicate_then_correction():
    async def body(engine):
        rt, events = chat(engine)
        rt.post_message("Alice", "NEW @agent btc")
        await asyncio.sleep(0.1)
        v = await rt.sequencer.submit("A1", "c:1", 1, "first")
        assert (v.kind, v.reply_seq) == ("ok", 2)
        r = rt.state.requests["c:1"]
        assert (r.emitted, r.last_reply_seq, r.settled, r.phase) == (1, 2, True, "answered")
        m = rt.state.messages[2]
        assert (m.sender, m.is_agent, m.reply_to, m.request_id, m.version, m.reply_kind) == ("agent", True, 1, "c:1", 1, "answer")

        v = await rt.sequencer.submit("A1", "c:1", 1, "again")
        assert v.kind == "duplicate" and rt.state.next_seq == 3  # nothing posted

        rt.post_message("Alice", "AMEND:1 make it 30d")
        await asyncio.sleep(0.1)
        v = await rt.sequencer.submit("A1", "c:1", 3, "Updated: second")
        assert (v.kind, v.reply_seq) == ("ok", 4)
        m = rt.state.messages[4]
        assert (m.reply_kind, m.reply_to, m.version) == ("correction", 2, 3)  # replies to the previous answer
        assert verdicts(events) == [(1, 1, "ok"), (1, 1, "duplicate"), (3, 3, "ok")]
        kinds = [e.type for e in events if e.actor == "sequencer"]
        assert kinds == ["answer_submitted", "gate_verdict", "reply_posted", "answer_submitted", "gate_verdict",
                         "answer_submitted", "gate_verdict", "reply_posted"]

    with_engine(body)


def test_stale_when_the_version_moved():
    async def body(engine):
        rt, events = chat(engine)
        rt.post_message("Alice", "NEW @agent btc")
        await asyncio.sleep(0.1)
        rt.post_message("Alice", "AMEND:1 30d")
        await asyncio.sleep(0.1)
        v = await rt.sequencer.submit("A1", "c:1", 1, "old")
        assert v.kind == "stale" and rt.state.requests["c:1"].emitted is None
        assert verdicts(events) == [(1, 2, "stale")]
        assert not any(e.type == "reply_posted" for e in events)

    with_engine(body)


def test_submit_waits_for_the_router_to_reach_the_barrier():
    async def body(engine):
        rt, events = chat(engine)
        rt.post_message("Alice", "NEW @agent btc")
        await asyncio.sleep(1.0)
        rt.post_message("Alice", "AMEND:1~0.5 30d")  # logged now, classified in 0.5 s
        rt.post_message("Bob", "CHATTER~0.25 lol")  # behind it in the router's queue
        t0 = engine.now()
        v = await rt.sequencer.submit("A1", "c:1", 1, "old")
        assert v.kind == "stale"
        assert round(engine.now() - t0, 6) == 0.75  # waited for both messages at or below the barrier
        sub = next(e for e in events if e.type == "answer_submitted")
        assert sub.payload.barrier == 3 and round(sub.t - t0, 6) == 0.0
        # A message logged after submission is outside the barrier and is not waited for.
        rt.post_message("Bob", "CHATTER~5 later")
        t1 = engine.now()
        barrier_before = rt.state.last_inbound_seq
        waiter = asyncio.ensure_future(rt.sequencer.submit("A1", "c:1", 2, "new"))
        await asyncio.sleep(0)
        rt.post_message("Bob", "CHATTER~5 even later")
        v = await waiter
        assert v.kind == "ok" and round(engine.now() - t1, 6) == 5.0
        subs = [e for e in events if e.type == "answer_submitted"]
        assert subs[-1].payload.barrier == barrier_before == 4

    with_engine(body)


def test_dep_unsettled():
    async def body(engine):
        rt, events = chat(engine)
        rt.post_message("Bob", "NEW @agent eth")
        rt.post_message("Bob", "FOLLOW_UP:1 same for sol")
        await asyncio.sleep(0.1)
        assert rt.state.requests["c:2"].depends_on == "c:1"
        v = await rt.sequencer.submit("A1", "c:2", 2, "sol")
        assert (v.kind, v.dep) == ("dep_unsettled", "c:1")
        assert [e.payload.dep for e in events if e.type == "gate_verdict"] == ["c:1"]
        assert (await rt.sequencer.submit("A1", "c:1", 1, "eth")).kind == "ok"
        assert (await rt.sequencer.submit("A1", "c:2", 2, "sol")).kind == "ok"
        # The parent is amended after its answer: it is unsettled again, and an in-flight
        # dependent would be held. An already answered one is left alone.
        rt.post_message("Bob", "FOLLOW_UP:1 and avax")
        rt.post_message("Bob", "AMEND:1 in eur")
        await asyncio.sleep(0.1)
        r5 = rt.state.requests["c:5"]
        assert r5.version == 6 and r5.turns[-1].kind == "dep_changed"
        assert r5.turns[-1].text == "The request this depends on changed: AMEND:1 in eur"
        assert rt.state.requests["c:2"].version == 2
        assert (await rt.sequencer.submit("A1", "c:5", 6, "avax")).kind == "dep_unsettled"

    with_engine(body)


def test_dropped_and_cancel_ack():
    async def body(engine):
        rt, events = chat(engine)
        rt.post_message("Alice", "NEW @agent btc")
        await asyncio.sleep(0.1)
        rt.post_message("Alice", "CANCEL:1 never mind")
        await asyncio.sleep(0.1)
        ack = rt.state.messages[3]
        assert (ack.reply_kind, ack.text, ack.reply_to, ack.version, ack.request_id) == ("cancel_ack", "Cancelled.", 2, None, "c:1")
        r = rt.state.requests["c:1"]
        assert (r.status, r.phase, r.settled) == ("cancelled", "cancelled", True)
        v = await rt.sequencer.submit("A1", "c:1", 1, "too late")
        assert v.kind == "dropped" and rt.state.next_seq == 4
        woken = [e for e in events if e.type == "agent_woken"]
        assert len(woken) == 1 and woken[0].actor == "router"  # so the agent stops

    with_engine(body)


def test_failure_reply():
    async def body(engine):
        rt, events = chat(engine)
        rt.post_message("Alice", "NEW @agent btc")
        await asyncio.sleep(0.1)
        rt.supervisor.fail("c:1", "step limit reached")
        rt.supervisor.fail("c:1", "again")  # no-op: terminal states are final
        m = rt.state.messages[2]
        assert (m.reply_kind, m.text, m.reply_to, m.version) == ("failure", "I couldn't complete this: step limit reached.", 1, None)
        assert rt.state.requests["c:1"].status == "failed"
        assert sum(1 for e in events if e.type == "request_failed") == 1
        assert (await rt.sequencer.submit("A1", "c:1", 1, "x")).kind == "dropped"

    with_engine(body)


def test_these_traces_pass_the_checker_in_live_mode():
    """Driving the sequencer by hand still yields a trace with I1 to I4, I6 to I8, I10, I12 intact."""

    async def body(engine):
        rt, events = chat(engine)
        rt.post_message("Alice", "NEW @agent btc")
        await asyncio.sleep(0.1)
        await rt.sequencer.submit("A1", "c:1", 1, "a")
        rt.post_message("Alice", "AMEND:1 30d")
        await asyncio.sleep(0.1)
        await rt.sequencer.submit("A1", "c:1", 1, "stale")
        await rt.sequencer.submit("A1", "c:1", 3, "b")
        return events

    events = with_engine(body)
    assert invariants.check(events, "live") == []
