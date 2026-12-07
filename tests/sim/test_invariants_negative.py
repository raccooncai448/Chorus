"""The checker must catch each kind of bad trace (spec 8.2): at least one hand-built
violation per invariant, so a broken checker cannot pass silently."""
from __future__ import annotations

from chorus import events as ev
from chorus.scenarios import load_scenario
from chorus.sim import invariants, runner
from chorus.state import Message
from tests.helpers import Trace


def names(events, mode="sim", scenario=None, bindings=None):
    return sorted({v.invariant for v in invariants.check(events, mode, scenario, bindings)})


def good() -> Trace:
    """One request, started, answered, by one agent."""
    t = Trace()
    r = t.new()
    t.spawn(r.id)
    t.start(r.id)
    t.phase("A1", "thinking")
    t.at(2.0).reply(r.id)
    t.phase("A1", "idle")
    return t


def test_good_trace_is_clean():
    assert invariants.check(good().finish(), "sim") == []


def test_good_trace_with_amend_correction_cancel_is_clean():
    t = good()
    rid = "c:1"
    t.at(3.0).amend(rid)
    t.at(4.0).reply(rid)
    t.at(5.0).cancel(rid)
    assert invariants.check(t.finish(), "sim") == []


def test_i1_answer_replies_to_wrong_message():
    t = Trace()
    r = t.new()
    t.msg("Bob", "hi")
    t.classified(2, "CHATTER")
    t.reply(r.id, reply_to=None)
    assert "I1" in names(t.finish())


def test_i1_correction_must_reply_to_previous_answer():
    t = good()
    t.amend("c:1")
    t.reply("c:1", reply_to=1)
    assert names(t.finish()) == ["I1"]


def test_i1_cancel_ack_must_reply_to_cancelling_message():
    t = good()
    t.cancel("c:1", ack=False)
    t.reply("c:1", kind="cancel_ack", text="Cancelled.", reply_to=1, gate=False)
    assert names(t.finish()) == ["I1"]


def test_i1_reply_without_request_id():
    t = good()
    m = Message(chat_id="c", seq=t.state.next_seq, sender="agent", is_agent=True, text="x", reply_kind="answer", version=1)
    e = ev.make("reply_posted", "sequencer", "c", message=m, request=t.row("c:1"), kind="answer")
    t.eid += 1
    e.eid, e.t = t.eid, t.t
    t.events.append(e)
    assert "I1" in names(t.finish())


def test_i2_stale_stamp_posted():
    t = Trace()
    r = t.new()
    t.amend(r.id)  # version is now 2
    t.reply(r.id, stamp=1)  # an answer that reflects version 1
    assert "I2" in names(t.finish())


def test_i2_posted_before_barrier_messages_were_classified():
    t = Trace()
    r = t.new()
    t.msg("Alice", "make it 30 days")  # logged, not yet classified: inside the barrier
    t.reply(r.id, stamp=1, barrier=2)
    t.classified(2, "CHATTER")
    assert names(t.finish()) == ["I2"]


def test_i2_reply_without_submission():
    t = Trace()
    r = t.new()
    t.reply(r.id, gate=False)
    assert names(t.finish()) == ["I2"]


def test_i3_unsettled_at_quiescence():
    t = Trace()
    t.new()
    assert names(t.finish()) == ["I3"]


def test_i3_amended_after_answer_and_never_corrected():
    t = good()
    t.amend("c:1")
    assert names(t.finish()) == ["I3"]


def test_i3_two_answers():
    t = good()
    t.amend("c:1")
    t.reply("c:1", kind="answer", reply_to=1)
    assert names(t.finish()) == ["I3"]


def test_i3_same_stamp_twice():
    t = good()
    t.reply("c:1", kind="correction")
    assert names(t.finish()) == ["I3"]


def test_i3_stamps_must_increase():
    t = Trace()
    r = t.new()
    t.amend(r.id)
    t.reply(r.id)  # stamp 2
    t.reply(r.id, kind="correction", stamp=1, text=t.canonical(r.id, 1))
    found = names(t.finish())
    assert "I3" in found and "I2" in found


def test_i4_follow_up_answered_before_its_dependency():
    t = Trace()
    r1 = t.new()
    r2 = t.create(t.msg("Alice", "same for SOL"), depends_on=r1.id)
    t.reply(r2.id)  # R1 has no answer yet
    t.reply(r1.id)
    assert names(t.finish()) == ["I4"]


def test_i5_head_of_line_blocking():
    scenario = load_scenario("burst")
    result = runner.run_scenario(scenario)
    assert invariants.check(result.events, "sim", scenario, result.bindings) == []
    events = [ev.parse(e.model_dump()) for e in result.events]
    last_reply = max(i for i, e in enumerate(events) if e.type == "reply_posted")
    for e in events[last_reply:]:
        e.t += 5.0  # the last answer arrives 5 s later than its script allows
    assert names(events, "sim", scenario) == ["I5"]
    assert names(events, "live", scenario) == []  # skipped for live traces


def test_i6_classified_twice():
    t = good()
    t.classified(1, "NEW")
    assert names(t.finish()) == ["I6"]


def test_i6_never_classified():
    t = good()
    t.msg("Bob", "hello")
    assert names(t.finish()) == ["I6"]


def test_i6_chatter_creates_a_request():
    t = Trace()
    m = t.msg("Bob", "lol")
    t.classified(m.seq, "CHATTER")
    r = t.create(m, classify=False)
    t.reply(r.id)
    assert "I6" in names(t.finish())


def test_i7_cancelled_then_failed():
    t = good()
    t.cancel("c:1")
    t.fail("c:1")
    assert names(t.finish()) == ["I11", "I7"]  # the failure is also undeclared
    assert names(t.events, "live") == ["I7"]


def test_i7_answer_after_cancel():
    t = Trace()
    r = t.new()
    t.cancel(r.id)
    t.reply(r.id, stamp=1)
    assert names(t.finish()) == ["I7"]


def test_i7_two_cancel_acks():
    t = good()
    m = t.cancel("c:1")
    t.reply("c:1", kind="cancel_ack", text="Cancelled.", reply_to=m.seq, gate=False)
    assert names(t.finish()) == ["I7"]


def test_i8_seq_gap():
    t = Trace()
    m = Message(chat_id="c", seq=3, sender="Bob", text="hi")
    t.add("message_logged", "ingest", message=m)
    t.classified(3, "CHATTER")
    assert names(t.finish()) == ["I8"]


def test_i8_event_ids_must_increase():
    t = good()
    events = t.finish()
    events[3].eid = events[2].eid
    assert names(events) == ["I8"]


def test_i8_time_must_not_decrease():
    t = good()
    events = t.finish()
    events[-2].t = 0.5
    assert names(events) == ["I8"]


def test_i9_text_does_not_match_stamp():
    t = Trace()
    r = t.new()
    t.reply(r.id, text="R1@1: something else")
    events = t.finish()
    assert names(events) == ["I9"]
    assert names(events, "live") == []  # skipped for live traces


def test_i10_two_live_agents_in_one_thread():
    t = good()
    t.spawn("c:1", "A2", phase="idle")
    assert names(t.finish()) == ["I10"]


def test_i11_undeclared_failure():
    t = Trace()
    r = t.new()
    t.fail(r.id)
    events = t.finish()
    assert names(events) == ["I11"]
    assert names(events, "live") == []


def test_i11_declared_failure_is_allowed():
    scenario = load_scenario("deadline")
    result = runner.run_scenario(scenario)
    assert invariants.check(result.events, "sim", scenario, result.bindings) == []
    assert invariants.check(result.events, "sim", scenario) == []  # binding derived from the trace
    assert names(result.events, "sim") == ["I11"]  # without the scenario nothing is declared


def test_i12_more_agents_working_than_slots():
    t = Trace(config={"MAX_ACTIVE_THREADS_PER_CHAT": 1})
    r1 = t.new()
    r2 = t.new("Bob")
    t.spawn(r1.id)
    t.spawn(r2.id)
    t.phase("A1", "thinking")
    t.phase("A2", "tool")
    t.reply(r1.id)
    t.reply(r2.id, agent_id="A2")
    t.phase("A1", "idle")
    t.phase("A2", "idle")
    assert names(t.finish()) == ["I12"]


def test_i12_agent_not_idle_at_quiescence():
    t = Trace()
    r = t.new()
    t.spawn(r.id)
    t.phase("A1", "thinking")
    t.reply(r.id)
    assert names(t.finish()) == ["I12"]


def test_l1_time_cap():
    t = good()
    events = t.finish("time_cap")
    assert names(events) == ["L1"]
    assert names(events, "mock") == []  # liveness is a simulator-only check


def test_l1_run_never_finished():
    assert names(good().events) == ["L1"]


def test_violation_names_invariant_event_and_reason():
    t = Trace()
    t.new()
    v = invariants.check(t.finish(), "sim")[0]
    assert v.invariant == "I3" and v.eid == t.eid and "not settled" in v.message
    assert str(v).startswith("I3 @eid")
