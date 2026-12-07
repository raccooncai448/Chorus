"""Race sweep (spec 8.4): one slow request and one amendment, swept across the agent's
submission from 200 ms before to 200 ms after in 5 ms steps, crossed with three router
latencies. Every run is violation-free and is classified by event order, not by time."""
from __future__ import annotations

import pytest

from chorus.sequencer import Sequencer, Verdict
from chorus.sim import invariants, runner
from tests.helpers import one_request_scenario

SUBMIT_AT = 5.0
OFFSETS_MS = list(range(-200, 201, 5))
LATENCIES = [0.0, 0.05, 0.3]


def outcome(result):
    ev = result.events
    amend_seq = result.bindings["main"].seq_of("m2")
    logged = next(e.eid for e in ev if e.type == "message_logged" and e.payload.message.seq == amend_seq)
    submitted = next(e.eid for e in ev if e.type == "answer_submitted")
    replies = [(e.payload.kind, e.payload.message.version) for e in ev if e.type == "reply_posted"]
    return logged < submitted, amend_seq, replies


@pytest.mark.parametrize("latency", LATENCIES)
def test_race_sweep(latency):
    seen = {"before": 0, "after": 0, "stale": 0}
    for off in OFFSETS_MS:
        scenario = one_request_scenario(amend_at=round(SUBMIT_AT + off / 1000.0, 3), router_latency=latency)
        result = runner.run_scenario(scenario)
        violations = invariants.check(result.events, "sim", scenario, result.bindings)
        assert violations == [], f"offset {off} ms: " + "; ".join(str(v) for v in violations)
        before, amend_seq, replies = outcome(result)
        if before:
            # The amendment was logged before the agent submitted: exactly one answer, at the
            # amendment's version, and no correction.
            assert replies == [("answer", amend_seq)], f"offset {off} ms: {replies}"
            seen["before"] += 1
        else:
            # Logged after submission: the old answer stands, then exactly one correction.
            assert replies == [("answer", 1), ("correction", amend_seq)], f"offset {off} ms: {replies}"
            seen["after"] += 1
        seen["stale"] += sum(1 for e in result.events if e.type == "gate_verdict" and e.payload.verdict == "stale")
    assert seen["before"] >= 40 and seen["after"] >= 40
    if latency > 0:
        assert seen["stale"] >= 1  # the barrier window was actually exercised


def test_sweep_catches_a_gate_without_the_stale_check(monkeypatch):
    """Sanity check of the method: break the gate and the checker must notice."""

    def broken_gate(self, request_id, stamp, text):
        r = self.rt.state.requests[request_id]
        if r.emitted == stamp:
            return self._verdict(r, stamp, "duplicate")
        kind = "answer" if r.emitted is None else "correction"
        self._verdict(r, stamp, "ok")
        msg = self._post(r, kind, text, r.origin_seq if kind == "answer" else r.last_reply_seq, stamp)
        return Verdict("ok", reply_seq=msg.seq)

    monkeypatch.setattr(Sequencer, "_gate_and_post", broken_gate)
    scenario = one_request_scenario(amend_at=SUBMIT_AT - 0.1, router_latency=0.3)
    result = runner.run_scenario(scenario)
    found = {v.invariant for v in invariants.check(result.events, "sim", scenario, result.bindings)}
    assert "I2" in found


def test_sweep_catches_a_sequencer_that_skips_the_barrier(monkeypatch):
    async def no_barrier(self, agent_id, request_id, stamp, text):
        from chorus import events as ev

        self.store.emit(
            ev.make(
                "answer_submitted", "sequencer", self.rt.chat_id,
                agent_id=agent_id, request_id=request_id, stamp=stamp, barrier=self.rt.state.last_inbound_seq,
            )
        )
        return self._gate_and_post(request_id, stamp, text)

    monkeypatch.setattr(Sequencer, "submit", no_barrier)
    scenario = one_request_scenario(amend_at=SUBMIT_AT - 0.1, router_latency=0.3)
    result = runner.run_scenario(scenario)
    found = {v.invariant for v in invariants.check(result.events, "sim", scenario, result.bindings)}
    assert "I2" in found
