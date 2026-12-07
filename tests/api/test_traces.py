"""Every committed trace passes the checker (spec 11, definition of done)."""
from __future__ import annotations

from pathlib import Path

import pytest

from chorus import events
from chorus.scenarios import load_scenario
from chorus.sim import invariants, metrics

TRACES = Path(__file__).resolve().parents[2] / "traces"
FILES = sorted(TRACES.glob("*.jsonl"))
REQUIRED = [
    "worked_example.mock", "worked_example.live", "burst.mock", "burst.serial", "stale_race.live", "agent_crash.mock",
]


def load(path: Path) -> list:
    return [events.parse(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_the_required_traces_are_committed():
    assert [n for n in REQUIRED if not (TRACES / f"{n}.jsonl").is_file()] == []


@pytest.mark.parametrize("path", FILES, ids=[p.stem for p in FILES])
def test_committed_trace_passes_the_checker(path: Path):
    trace = load(path)
    started = trace[0]
    assert started.type == "run_started" and trace[-1].type == "run_finished"
    assert trace[-1].payload.reason == "quiescent"
    scenario_name, _, tag = path.stem.rpartition(".")
    assert started.payload.scenario == scenario_name
    assert started.payload.mode == ("live" if tag.startswith("live") else "mock")
    # live traces skip I5, I9 and I11 (the checker does that from the mode)
    assert invariants.check(trace, started.payload.mode, load_scenario(scenario_name)) == []


def by_type(trace: list, type_: str) -> list:
    return [e for e in trace if e.type == type_]


def test_what_the_demo_traces_show():
    serial = metrics.compute(load(TRACES / "burst.serial.jsonl"))
    concurrent = metrics.compute(load(TRACES / "burst.mock.jsonl"))
    assert serial.median_first_reply_s > 3 * concurrent.median_first_reply_s
    crash = load(TRACES / "agent_crash.mock.jsonl")
    assert len(by_type(crash, "agent_crashed")) == 1 and len(by_type(crash, "reply_posted")) == 1
    for name in ("worked_example.mock", "worked_example.live"):
        trace = load(TRACES / f"{name}.jsonl")
        m = metrics.compute(trace)
        assert m.stale_verdicts >= 1 and m.corrections >= 1, name
        assert any(e.payload.from_version > 0 for e in by_type(trace, "agent_folded")), name
    live = metrics.compute(load(TRACES / "worked_example.live.jsonl"))
    assert 45.0 <= live.duration_s <= 75.0
    race = load(TRACES / "stale_race.live.jsonl")
    assert any(e.payload.verdict == "stale" for e in by_type(race, "gate_verdict"))
