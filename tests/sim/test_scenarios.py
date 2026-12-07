"""Every scenario runs in the simulator with zero violations and all assertions (spec 8.3),
plus the worked-example timeline, determinism, and rebuild == live state."""
from __future__ import annotations

import pytest

from chorus.scenarios import list_scenarios, load_scenario
from chorus.sim import assertions, invariants, metrics, runner
from chorus.state import rebuild
from tests.helpers import strip

SCENARIOS = list_scenarios()
SHIPPED = [
    "worked_example", "burst", "stale_race", "rapid_amendments", "third_party_amend", "follow_up_chain",
    "amend_parent_midflight", "cancel_midflight", "cancel_after_answer", "late_correction",
    "follow_up_after_expiry", "chatter_heavy", "agent_crash", "overload", "ambiguous_default", "deadline",
]


def test_the_library_is_complete():
    assert sorted(SHIPPED) == sorted(set(SHIPPED) & set(SCENARIOS))
    for name in SCENARIOS:
        assert load_scenario(name).assertions, f"{name} has no assertions"


@pytest.mark.parametrize("name", SCENARIOS)
def test_scenario(name):
    scenario = load_scenario(name)
    result = runner.run_scenario(scenario)
    assert result.finished_reason == "quiescent"
    violations = invariants.check(result.events, "sim", scenario, result.bindings)
    assert violations == [], "\n".join(str(v) for v in violations)
    assert assertions.evaluate(result) == []
    assert all(not held for held in result.slots_held.values()), "a work slot leaked"


@pytest.mark.parametrize("name", SCENARIOS)
def test_serial_run_is_also_clean(name):
    scenario = load_scenario(name)
    result = runner.run_scenario(scenario, overrides={"MAX_ACTIVE_THREADS_PER_CHAT": 1})
    violations = invariants.check(result.events, "sim", scenario, result.bindings)
    assert violations == [], "\n".join(str(v) for v in violations)
    assert assertions.max_working(result.events) <= 1


@pytest.mark.parametrize("name", SCENARIOS)
def test_determinism(name):
    a = runner.run(name, 7)
    b = runner.run(name, 7)
    assert strip(a) == strip(b)


@pytest.mark.parametrize("name", SCENARIOS)
def test_checker_derives_the_binding_from_the_trace(name):
    scenario = load_scenario(name)
    assert invariants.check(runner.run(scenario), "sim", scenario) == []


def test_worked_example_timeline():
    """The expected simulator timeline in spec 10.1, to within 0.01 s."""
    result = runner.run_scenario("worked_example")
    ev = result.events
    b = result.bindings["main"]

    def near(actual: float, expected: float) -> bool:
        return abs(actual - expected) <= 0.01

    def one(pred):
        found = [e for e in ev if pred(e)]
        assert len(found) == 1, found
        return found[0]

    def seq_of(mid):
        return b.seq_of(mid)

    r1, r2, r3 = "main:1", "main:2", "main:6"
    assert [seq_of(m) for m in ("m1", "m2", "m3", "m4", "m5", "m6", "m7")] == [1, 2, 3, 5, 6, 8, 10]

    created = {e.payload.request.id: e for e in ev if e.type == "request_created"}
    assert list(created) == [r1, r2, r3]
    assert near(created[r1].t, 0.0) and created[r1].payload.request.version == 1
    assert near(created[r2].t, 1.0)
    assert near(created[r3].t, 5.0) and created[r3].payload.request.thread_id == r2
    started = [e for e in ev if e.type == "request_started"]
    assert started[0].payload.agent_id == "A1" and near(started[0].t, 0.0)
    assert started[1].payload.agent_id == "A2" and near(started[1].t, 1.0)

    chatter = one(lambda e: e.type == "message_classified" and e.payload.kind == "CHATTER")
    assert chatter.payload.seq == 3 and near(chatter.t, 2.0)

    replies = [e for e in ev if e.type == "reply_posted"]
    got = [(round(e.t, 2), e.payload.message.seq, e.payload.message.request_id, e.payload.kind, e.payload.message.version) for e in replies]
    assert got == [
        (3.0, 4, r2, "answer", 2),
        (7.0, 7, r3, "answer", 6),
        (19.1, 9, r1, "answer", 8),
        (29.9, 11, r1, "correction", 10),
    ]

    amends = [e for e in ev if e.type == "request_amended"]
    assert [(round(e.t, 2), e.payload.request.version) for e in amends] == [(4.0, 5), (14.2, 8), (25.0, 10)]
    folds = [e for e in ev if e.type == "agent_folded" and e.payload.request_id == r1]
    assert near(folds[1].t, 4.6) and (folds[1].payload.from_version, folds[1].payload.to_version) == (1, 5)
    woken = [e for e in ev if e.type == "agent_woken" and e.payload.request_id == r3]
    assert len(woken) == 1 and woken[0].payload.agent_id == "A2" and near(woken[0].t, 5.0)

    m6 = one(lambda e: e.type == "message_logged" and e.payload.message.seq == 8)
    assert near(m6.t, 14.0)
    submit = next(e for e in ev if e.type == "answer_submitted" and e.payload.request_id == r1)
    assert near(submit.t, 14.1) and (submit.payload.stamp, submit.payload.barrier) == (5, 8)
    stale = one(lambda e: e.type == "gate_verdict" and e.payload.verdict == "stale")
    assert near(stale.t, 14.2) and (stale.payload.stamp, stale.payload.version) == (5, 8)
    assert m6.eid < submit.eid < stale.eid
    assert result.metrics().stale_verdicts == 1 and result.metrics().corrections == 1


@pytest.mark.parametrize("name", SCENARIOS)
def test_rebuild_equals_live_state(name, tmp_path):
    """Folding the persisted events gives exactly the state the engine ended with."""
    db = str(tmp_path / "run.db")
    result = runner.run_scenario(name, db_path=db)
    from chorus.store import EventStore

    store = EventStore(db)
    persisted = store.events()
    store.close()
    assert strip(persisted) == strip(result.events)
    live = rebuild(result.events)
    again = rebuild(persisted)
    assert {k: v.model_dump() for k, v in live.items()} == {k: v.model_dump() for k, v in again.items()}
    # Applying a trace twice changes nothing: the events carry rows that are already normalised.
    twice = rebuild(persisted + [])
    for e in persisted:
        from chorus.state import apply

        apply(twice[e.chat_id], e)
    assert {k: v.model_dump(exclude={"routed_seq"}) for k, v in twice.items()} == {
        k: v.model_dump(exclude={"routed_seq"}) for k, v in again.items()
    }


def test_burst_metrics_and_baseline():
    scenario = load_scenario("burst")
    serial, concurrent = metrics.baselines(scenario)
    assert concurrent.median_first_reply_s == pytest.approx(2.75)
    assert serial.median_first_reply_s == pytest.approx(13.625)
    assert concurrent.requests == serial.requests == 8
    assert concurrent.classified_by_method == {"oracle": 8}
    text = metrics.format_metrics(concurrent, serial)
    assert "speedup vs serial" in text


def test_failed_assertion_is_reported():
    scenario = load_scenario("late_correction")
    result = runner.run_scenario(scenario)
    result.scenario = scenario.model_copy(
        update={"assertions": [assertions.ReplyCount(type="reply_count", request="m1", count=5)]}
    )
    assert assertions.evaluate(result) == ["reply_count: m1 has 2 replies"]
