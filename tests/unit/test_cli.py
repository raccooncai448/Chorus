"""CLI: sim, export-schema, and the stubs other work fills in."""
from __future__ import annotations

import json

import pytest

from chorus import cli, events


def test_sim_prints_transcript_verdicts_violations_and_metrics(capsys):
    assert cli.main(["sim", "worked_example"]) == 0
    out = capsys.readouterr().out
    for part in ("-- transcript", "-- gate verdicts", "-- violations\nnone", "all 8 passed", "-- metrics",
                 "serial median", "stale refused       1", "[R1 v10 correction]", "stale"):
        assert part in out, part


def test_sim_serial_and_trace_file(capsys, tmp_path):
    path = tmp_path / "t.jsonl"
    assert cli.main(["sim", "burst", "--serial", "--trace", str(path), "--override", "KEEP_ALIVE_S=10"]) == 0
    out = capsys.readouterr().out
    assert "first reply median  13.62 s" in out and "skipped (overrides given)" in out
    lines = path.read_text().splitlines()
    parsed = [events.parse(line) for line in lines]
    assert parsed[0].type == "run_started" and parsed[0].payload.config["MAX_ACTIVE_THREADS_PER_CHAT"] == 1
    assert parsed[-1].type == "run_finished"


def test_export_schema(capsys):
    assert cli.main(["export-schema"]) == 0
    schema = json.loads(capsys.readouterr().out)
    assert schema == events.json_schema()
    assert "ReplyPosted" in schema["$defs"] and "Request" in schema["$defs"]


@pytest.mark.parametrize("argv", [["serve"], ["record", "burst"], ["eval-router"]])
def test_subcommands_exist(argv):
    args = cli.build_parser().parse_args(argv)
    assert callable(args.func)


def test_unknown_command_exits():
    with pytest.raises(SystemExit):
        cli.main(["dance"])
