"""Process recovery (spec 5.5, 8.6): run part of a scenario against a file database, drop
the engine, start a new one with recovery, finish, and check the whole trace."""
from __future__ import annotations

import pytest

from chorus.scenarios import load_scenario
from chorus.sim import invariants, runner
from chorus.store import EventStore
from tests.helpers import strip


def crash_and_recover(name: str, stop_at: float, tmp_path):
    scenario = load_scenario(name)
    db = str(tmp_path / f"{name}-{stop_at}.db")
    first = runner.run_scenario(scenario, db_path=db, stop_at=stop_at)
    assert first.finished_reason is None
    assert not any(e.type == "run_finished" for e in first.events)
    second = runner.run_scenario(scenario, db_path=db, recover=True)
    return scenario, first, second


def check_recovered(scenario, first, second):
    assert second.finished_reason == "quiescent"
    events = second.events
    assert strip(events[: len(first.events)]) == strip(first.events)  # the log was continued, not rewritten
    violations = invariants.check(events, "sim", scenario, second.bindings)
    assert violations == [], "\n".join(str(v) for v in violations)
    replies = [(e.payload.message.request_id, e.payload.kind, e.payload.message.version) for e in events if e.type == "reply_posted"]
    assert len(replies) == len(set(replies)), "a reply was posted twice"
    assert not any(e.type == "request_failed" for e in events)
    return events


def test_recover_worked_example_halfway(tmp_path):
    scenario, first, second = crash_and_recover("worked_example", 10.0, tmp_path)
    events = check_recovered(scenario, first, second)
    crashed = [e for e in events if e.type == "agent_crashed"]
    assert [e.payload.error for e in crashed] == ["process restart", "process restart"]
    assert [e.payload.agent.id for e in events if e.type == "agent_spawned" and e.payload.seeded] == ["A3"]
    # R2 and R3 were answered before the crash and are not answered again.
    assert [e.payload.message.request_id for e in events if e.type == "reply_posted"] == [
        "main:2", "main:6", "main:1", "main:1",
    ]
    b = second.bindings["main"]
    final = {r.id: r for r in _final(events).requests.values()}
    assert final["main:1"].emitted == b.seq_of("m7") and final["main:1"].restarts == 1
    assert all(r.settled for r in final.values())
    # t continues from where the first process stopped.
    restart = crashed[0]
    assert restart.t >= first.events[-1].t


def _final(events):
    from chorus.state import rebuild

    return rebuild(events)["main"]


@pytest.mark.parametrize("stop_at", [0.5, 2.5, 4.3, 6.0, 9.0, 14.05, 14.15, 16.0, 19.5, 26.0, 29.0])
def test_recover_worked_example_at_any_point(stop_at, tmp_path):
    scenario, first, second = crash_and_recover("worked_example", stop_at, tmp_path)
    events = check_recovered(scenario, first, second)
    final = _final(events)
    assert len(final.requests) == 3
    assert final.requests["main:1"].emitted == second.bindings["main"].seq_of("m7")


@pytest.mark.parametrize(
    "name,stop_at",
    [("stale_race", 5.0), ("follow_up_chain", 3.0), ("amend_parent_midflight", 5.0), ("burst", 2.0),
     ("overload", 6.0), ("cancel_midflight", 1.0), ("chatter_heavy", 8.0), ("rapid_amendments", 1.5)],
)
def test_recover_other_scenarios(name, stop_at, tmp_path):
    scenario, first, second = crash_and_recover(name, stop_at, tmp_path)
    events = check_recovered(scenario, first, second)
    assert all(r.settled for r in _final(events).requests.values())


def test_recovery_reenqueues_unrouted_messages(tmp_path):
    """stale_race is stopped while its amendment is logged but not yet classified."""
    scenario, first, second = crash_and_recover("stale_race", 5.0, tmp_path)
    assert sum(1 for e in first.events if e.type == "message_logged") == 2
    assert sum(1 for e in first.events if e.type == "message_classified") == 1
    events = check_recovered(scenario, first, second)
    assert sum(1 for e in events if e.type == "message_classified") == 2
    final = _final(events)
    assert final.requests["main:1"].emitted == 2
    assert [e.payload.kind for e in events if e.type == "reply_posted"] == ["answer"]


def test_recovered_database_holds_the_whole_trace(tmp_path):
    _scenario, _first, second = crash_and_recover("worked_example", 10.0, tmp_path)
    store = EventStore(str(tmp_path / "worked_example-10.0.db"))
    try:
        assert strip(store.events()) == strip(second.events)
        states = store.rebuild()
        assert states["main"].model_dump() == _final(second.events).model_dump()
    finally:
        store.close()
