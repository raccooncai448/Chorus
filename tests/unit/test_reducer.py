"""state.apply: each event type, derived fields, and the board (spec 4.2, 4.3)."""
from __future__ import annotations

from chorus import events as ev
from chorus.state import Board, ChatState, Request, Turn, apply, rebuild
from tests.helpers import Trace


def test_message_logged_and_classified():
    t = Trace(start=False)
    m = t.at(1.5).msg("Alice", "hello @Agent")
    st = t.state
    assert st.messages[1] is m and m.t == 1.5 and m.mentions_agent
    assert (st.next_seq, st.last_inbound_seq, st.routed_seq) == (2, 1, 0)
    t.classified(1, "NEW")
    assert st.routed_seq == 1


def test_request_created_sets_derived_fields():
    t = Trace(start=False)
    r = t.at(2.0).new()
    assert (r.phase, r.settled, r.created_t, r.updated_t, r.started_t) == ("queued", False, 2.0, 2.0, None)
    assert t.state.threads == {r.id: None}
    assert list(t.state.requests) == [r.id] and r.label == "R1"


def test_started_working_then_answered_then_correcting():
    t = Trace(start=False)
    rid = t.new().id
    t.at(1.0).start(rid)
    r = t.state.requests[rid]
    assert (r.phase, r.started_t, r.updated_t) == ("working", 1.0, 1.0)
    t.at(3.0).reply(rid)
    r = t.state.requests[rid]
    assert (r.phase, r.emitted, r.last_reply_seq, r.settled, r.updated_t) == ("answered", 1, 2, True, 3.0)
    assert t.state.messages[2].is_agent and t.state.messages[2].t == 3.0 and t.state.next_seq == 3
    assert t.state.last_inbound_seq == 1  # replies are not inbound
    t.at(4.0).amend(rid)
    r = t.state.requests[rid]
    assert (r.phase, r.version, r.settled, r.updated_t) == ("correcting", 3, False, 4.0)
    t.at(5.0).start(rid)
    r = t.state.requests[rid]
    assert (r.phase, r.started_t) == ("correcting", 1.0)  # started_t is the first start
    t.at(6.0).reply(rid)
    r = t.state.requests[rid]
    assert (r.phase, r.emitted, r.last_reply_seq, r.settled) == ("answered", 3, 4, True)


def test_amend_before_answer_keeps_phase():
    t = Trace(start=False)
    rid = t.new().id
    t.amend(rid)
    assert t.state.requests[rid].phase == "queued"
    t.start(rid)
    t.amend(rid)
    assert t.state.requests[rid].phase == "working"


def test_cancel_fail_restart():
    t = Trace(start=False)
    a, b, c = t.new().id, t.new("Bob").id, t.new("Carol").id
    t.cancel(a)
    ra = t.state.requests[a]
    assert (ra.status, ra.phase, ra.settled, ra.emitted) == ("cancelled", "cancelled", True, None)
    assert t.state.messages[t.state.next_seq - 1].reply_kind == "cancel_ack"
    t.fail(b)
    rb = t.state.requests[b]
    assert (rb.status, rb.phase, rb.settled) == ("failed", "failed", True)
    t.start(c)
    row = t.row(c)
    row.restarts += 1
    t.at(9.0).add("request_restarted", "supervisor", request=row, agent_id="A1")
    rc = t.state.requests[c]
    assert (rc.phase, rc.restarts, rc.updated_t, rc.settled) == ("queued", 1, 9.0, False)


def test_agent_rows_and_thread_liveness():
    t = Trace(start=False)
    rid = t.new().id
    t.spawn(rid)
    st = t.state
    assert st.threads[rid] == "A1" and st.agents["A1"].live and st.agents["A1"].phase == "queued"
    t.at(2.0).phase("A1", "idle")
    assert st.agents["A1"].idle_since_t == 2.0
    t.at(3.0).phase("A1", "thinking")
    assert st.agents["A1"].idle_since_t is None
    folded = st.agents["A1"].model_copy(deep=True, update={"applied": {rid: 1}})
    t.add("agent_folded", "agent:A1", agent=folded, request_id=rid, from_version=0, to_version=1)
    assert st.agents["A1"].applied == {rid: 1}
    t.add("agent_retired", "agent:A1", agent=st.agents["A1"].model_copy(deep=True), reason="idle")
    assert st.threads[rid] is None and not st.agents["A1"].live and st.agents["A1"].phase == "retired"
    t.spawn(rid, "A2")
    t.add("agent_crashed", "supervisor", agent=st.agents["A2"].model_copy(deep=True), error="x")
    assert st.threads[rid] is None and st.agents["A2"].phase == "crashed" and not st.agents["A2"].live


def test_events_that_change_no_rows():
    t = Trace()
    rid = t.new().id
    before = t.state.model_dump()
    t.add("agent_woken", "router", agent_id="A1", request_id=rid)
    t.add("tool_started", "agent:A1", agent_id="A1", request_id=rid, tool="noop", args={"seconds": 1})
    t.add("tool_finished", "agent:A1", agent_id="A1", request_id=rid, tool="noop", ms=1000.0, ok=True)
    t.add("answer_drafted", "agent:A1", agent_id="A1", request_id=rid, stamp=1)
    t.add("answer_submitted", "sequencer", agent_id="A1", request_id=rid, stamp=1, barrier=1)
    t.add("gate_verdict", "sequencer", request_id=rid, stamp=1, version=1, verdict="stale")
    t.add("run_finished", "system", reason="quiescent")
    assert t.state.model_dump() == before


def test_every_event_type_is_handled_or_known_inert():
    inert = {"run_started", "run_finished", "agent_woken", "tool_started", "tool_finished",
             "answer_drafted", "answer_submitted", "gate_verdict"}
    import inspect

    from chorus import state

    src = inspect.getsource(state.apply)
    for name in ev.PAYLOADS:
        assert (f'"{name}"' in src) != (name in inert), name


def test_rebuild_from_wire_format_round_trip():
    t = Trace()
    rid = t.new().id
    t.spawn(rid)
    t.start(rid)
    t.at(1.0).amend(rid)
    t.at(2.0).reply(rid)
    events = t.finish()
    wire = [ev.parse(e.model_dump_json()) for e in events]
    assert rebuild(wire)["c"].model_dump() == t.state.model_dump()
    assert rebuild(events)["c"].model_dump() == t.state.model_dump()


def test_the_persisted_event_carries_the_row_after_the_change():
    t = Trace(start=False)
    rid = t.new().id
    e = t.at(2.0).add("request_started", "agent:A1", request=t.row(rid), agent_id="A1")
    assert e.payload.request.phase == "working" and e.payload.request.started_t == 2.0
    t.at(3.0).reply(rid)
    posted = t.events[-1].payload
    assert posted.request.emitted == 1 and posted.request.settled and posted.request.phase == "answered"
    assert posted.message.t == 3.0


def _req(chat, seq, **kw):
    base = {
        "id": f"{chat}:{seq}", "label": f"R{seq}", "chat_id": chat, "thread_id": f"{chat}:{seq}", "origin_seq": seq,
        "requester": "Alice", "turns": [Turn(seq=seq, sender="Alice", text="x", kind="create")], "version": seq,
    }
    base.update(kw)
    return Request(**base)


def test_board_queries():
    st = ChatState(chat_id="c")
    r1 = _req("c", 1, emitted=1, settled=True, updated_t=10.0)
    r2 = _req("c", 2, thread_id="c:1", depends_on="c:1", updated_t=20.0)
    r3 = _req("c", 3, thread_id="c:1", depends_on="c:2", updated_t=30.0)
    r4 = _req("c", 4, thread_id="c:1", depends_on="c:1", emitted=4, settled=True, updated_t=5.0)
    r5 = _req("c", 5, status="cancelled", settled=True, updated_t=40.0)
    r6 = _req("c", 6, thread_id="c:1", depends_on="c:4", updated_t=1.0)
    for r in (r1, r2, r3, r4, r5, r6):
        st.requests[r.id] = r
    b = Board(st)
    assert b.get("c:2") is r2
    assert [r.id for r in b.thread_requests("c:1")] == ["c:1", "c:2", "c:3", "c:4", "c:6"]
    assert [r.id for r in b.unsettled("c:1")] == ["c:2", "c:3", "c:6"]
    # Transitive through in-flight dependents only: R6 hangs off the answered R4 and is left alone.
    assert [r.id for r in b.in_flight_dependents("c:1")] == ["c:2", "c:3"]
    assert [r.id for r in b.in_flight_dependents("c:2")] == ["c:3"]
    # Candidates: active and (unsettled or recently updated), most recently updated first.
    assert [r.id for r in b.candidates(now=100.0, window_s=600)] == ["c:3", "c:2", "c:1", "c:4", "c:6"]
    assert [r.id for r in b.candidates(now=1000.0, window_s=600)] == ["c:3", "c:2", "c:6"]
    assert [r.id for r in b.candidates(now=100.0, window_s=600, cap=2)] == ["c:3", "c:2"]
    assert b.live_agent("c:1") is None


def test_board_live_agent():
    t = Trace(start=False)
    rid = t.new().id
    t.spawn(rid)
    b = Board(t.state)
    assert b.live_agent(rid).id == "A1"
    t.add("agent_crashed", "supervisor", agent=t.state.agents["A1"].model_copy(deep=True), error="x")
    assert b.live_agent(rid) is None


def test_apply_ignores_clock_and_is_pure():
    """Two folds of the same events give equal state: no clocks, no randomness."""
    t = Trace()
    rid = t.new().id
    t.reply(rid)
    wire = [e.model_dump_json() for e in t.events]
    a, b = ChatState(chat_id="c"), ChatState(chat_id="c")
    for w in wire:
        apply(a, ev.parse(w))
    for w in wire:
        apply(b, ev.parse(w))
    assert a.model_dump() == b.model_dump()
