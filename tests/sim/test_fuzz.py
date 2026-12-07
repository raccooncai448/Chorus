"""The fuzzer (spec 8.5). `make fuzz SEEDS=500` is the full run; this keeps a slice in pytest."""
from __future__ import annotations

from chorus import cli
from chorus.scenarios import parse_scenario
from chorus.sim import fuzz, invariants, runner
from tests.helpers import strip


def test_generator_is_deterministic_and_round_trips_through_yaml():
    for seed in (0, 1, 17):
        a, b = fuzz.generate(seed), fuzz.generate(seed)
        assert a.to_yaml() == b.to_yaml()
        assert parse_scenario(a.to_yaml()).model_dump() == a.model_dump()


def test_generator_covers_the_message_kinds():
    kinds, kills, caps, keep = set(), 0, 0, 0
    for seed in range(60):
        s = fuzz.generate(seed)
        assert 2 <= len(s.people) <= 6 and 5 <= len(s.messages) <= 40
        kinds |= {m.expect.kind for m in s.messages}
        kills += len(s.kills)
        caps += "MAX_ACTIVE_THREADS_PER_CHAT" in s.overrides
        keep += "KEEP_ALIVE_S" in s.overrides
    assert kinds == {"NEW", "AMEND", "FOLLOW_UP", "CANCEL", "CHATTER"}
    assert kills and caps and keep


def test_fuzz_seeds_are_clean():
    stats = fuzz.Stats()
    for seed in range(60):
        failure = fuzz.run_seed(seed, stats)
        assert failure is None, f"seed {seed}:\n" + "\n".join(failure.lines) + "\n" + failure.scenario_yaml
    assert stats.seeds == 60 and stats.replies > 0 and stats.corrections > 0 and stats.crashes > 0


def test_fuzz_run_is_deterministic():
    scenario = fuzz.generate(11)
    assert strip(runner.run(scenario, 11)) == strip(runner.run(scenario, 11))


def test_fuzz_reports_a_failure(monkeypatch, capsys):
    """A broken engine makes `chorus fuzz` print the seed, the violations and the YAML, and exit non-zero."""
    real = invariants.check

    def check(events, mode="sim", scenario=None, bindings=None):
        return real(events, mode, scenario, bindings) + [invariants.Violation("I0", 1, "main", "injected")]

    monkeypatch.setattr(invariants, "check", check)
    assert cli.main(["fuzz", "--seeds", "3"]) == 1
    out = capsys.readouterr().out
    assert "FAILED seed 0" in out and "I0 @eid 1" in out and "name: fuzz_0" in out


def test_fuzz_cli_clean_exit(capsys):
    assert cli.main(["fuzz", "--seeds", "5"]) == 0
    assert "5 seeds, 0 violations" in capsys.readouterr().out
