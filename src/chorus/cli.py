"""chorus serve | sim | fuzz | record | eval-router | export-schema.

Each subcommand is one `_add_<name>(subparsers)` function that registers its arguments and
sets `func`."""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

# ---- sim ----


def transcript(events: list[Any]) -> str:
    """The chat as people saw it: one line per message, in seq order."""
    lines = []
    labels: dict[str, str] = {}
    for e in events:
        if e.type == "request_created":
            labels[e.payload.request.id] = e.payload.request.label
        if e.type == "message_logged":
            m = e.payload.message
            ref = f" (re #{m.reply_to})" if m.reply_to is not None else ""
            lines.append(f"{e.t:8.3f}  #{m.seq:<3} {m.sender:>6}{ref}: {m.text}")
        elif e.type == "reply_posted":
            m = e.payload.message
            tag = labels.get(m.request_id or "", "?")
            if m.version is not None:
                tag += f" v{m.version}"
            lines.append(f"{e.t:8.3f}  #{m.seq:<3} {'agent':>6} (re #{m.reply_to}) [{tag} {e.payload.kind}]: {m.text}")
    return "\n".join(lines)


def verdict_table(events: list[Any]) -> str:
    labels: dict[str, str] = {}
    rows = [f"{'t':>8}  {'request':<8} {'stamp':>5} {'version':>7}  verdict"]
    for e in events:
        if e.type == "request_created":
            labels[e.payload.request.id] = e.payload.request.label
        if e.type == "gate_verdict":
            p = e.payload
            rows.append(f"{e.t:8.3f}  {labels.get(p.request_id, '?'):<8} {p.stamp:>5} {p.version:>7}  {p.verdict}")
    return "\n".join(rows)


def cmd_sim(args: argparse.Namespace) -> int:
    from chorus.scenarios import load_scenario
    from chorus.sim import assertions, invariants, metrics, runner

    scenario = load_scenario(args.scenario)
    overrides: dict[str, Any] = {}
    for item in args.override or []:
        key, _, value = item.partition("=")
        overrides[key] = json.loads(value)
    if args.serial:
        overrides["MAX_ACTIVE_THREADS_PER_CHAT"] = 1
    result = runner.run_scenario(scenario, args.seed, overrides)
    violations = invariants.check(result.events, "sim", scenario, result.bindings)
    failed = assertions.evaluate(result) if not overrides else []
    if args.trace:
        with open(args.trace, "w", encoding="utf-8") as f:
            f.writelines(e.model_dump_json() + "\n" for e in result.events)
    print(f"== {scenario.name}: {scenario.description}")
    print(f"   {len(result.events)} events, finished: {result.finished_reason}\n")
    print("-- transcript")
    print(transcript(result.events))
    print("\n-- gate verdicts")
    print(verdict_table(result.events))
    print("\n-- violations")
    print("\n".join(str(v) for v in violations) if violations else "none")
    print("\n-- assertions")
    if overrides:
        print("skipped (overrides given)")
    else:
        print("\n".join(f"FAILED {f}" for f in failed) if failed else f"all {len(scenario.assertions)} passed")
    print("\n-- metrics")
    serial = None if args.serial else result.serial_metrics()
    print(metrics.format_metrics(result.metrics(), serial))
    return 1 if violations or failed else 0


def _add_sim(sub: Any) -> None:
    p = sub.add_parser("sim", help="run one scenario in the simulator")
    p.add_argument("scenario", help="scenario name (from scenarios/) or a path to a YAML file")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--serial", action="store_true", help="one work slot: the serial baseline")
    p.add_argument("--override", action="append", metavar="KEY=JSON", help="a settings override, repeatable")
    p.add_argument("--trace", metavar="PATH", help="also write the trace as JSON lines")
    p.set_defaults(func=cmd_sim)


# ---- fuzz ----


def cmd_fuzz(args: argparse.Namespace) -> int:
    from chorus.sim import fuzz

    first = args.start
    stats = fuzz.Stats()
    for seed in range(first, first + args.seeds):
        failure = fuzz.run_seed(seed, stats)
        if failure is not None:
            print(f"FAILED seed {seed}")
            print("\n".join(f"  {line}" for line in failure.lines))
            print("\n# scenario (save it and replay with: chorus sim <file>)")
            print(failure.scenario_yaml)
            return 1
        if args.verbose:
            print(f"seed {seed}: ok")
    print(f"fuzz: {args.seeds} seeds, 0 violations")
    print(stats.summary())
    return 0


def _add_fuzz(sub: Any) -> None:
    p = sub.add_parser("fuzz", help="run random scenarios through the simulator and the invariant checker")
    p.add_argument("--seeds", type=int, default=100, help="number of seeds (0 to N-1)")
    p.add_argument("--start", type=int, default=0, help="first seed")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_fuzz)


# ---- export-schema ----


def cmd_export_schema(args: argparse.Namespace) -> int:
    from chorus import events

    print(json.dumps(events.json_schema(), indent=2))
    return 0


def _add_export_schema(sub: Any) -> None:
    p = sub.add_parser("export-schema", help="print the JSON Schema of the event wire format")
    p.set_defaults(func=cmd_export_schema)


# ---- serve ----


def cmd_serve(args: argparse.Namespace) -> int:
    """The API server. The app reads its options from the environment so that the reloader's
    child process sees them too."""
    import logging
    import os

    import uvicorn

    os.environ["CHORUS_RECOVER"] = "1" if args.recover else "0"
    os.environ["CHORUS_MOCK"] = "1" if args.mock else "0"
    if args.static:
        os.environ["CHORUS_STATIC"] = args.static
    if args.db:
        os.environ["CHORUS_DB"] = args.db
    logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # request lines only; never headers
    uvicorn.run(
        "chorus.api.app:create_app", factory=True, host=args.host, port=args.port, reload=args.reload,
        reload_dirs=["src"] if args.reload else None, ws_ping_interval=15.0, ws_ping_timeout=30.0,
    )
    return 0


def _add_serve(sub: Any) -> None:
    p = sub.add_parser("serve", help="run the API server (fresh database unless --recover)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--reload", action="store_true")
    p.add_argument("--recover", action="store_true", help="continue from the existing database")
    p.add_argument("--mock", action="store_true", help="mock mode only: skip the model probe even with a key")
    p.add_argument("--static", metavar="DIR", help="serve the built web app from this directory (default web/dist)")
    p.add_argument("--db", metavar="PATH", help="SQLite file (default: DB_PATH)")
    p.set_defaults(func=cmd_serve)


# ---- record ----


async def record_run(
    scenario: Any,
    mode: str = "mock",
    *,
    speed: float = 1.0,
    serial: bool = False,
    settings: Any = None,
    kit: Any = None,
) -> tuple[list[str], Any]:
    """Play a scenario on a fresh in-memory server engine with the real clock. Returns the
    trace as JSON lines (serialised as each event was committed) and the player."""
    from chorus.config import load_settings
    from chorus.engine import Engine
    from chorus.player import ScenarioPlayer

    settings = settings or load_settings()
    engine = Engine(settings, mode=mode, db_path=":memory:")
    lines: list[str] = []
    engine.subscribe(lambda e: lines.append(e.model_dump_json()))
    player = ScenarioPlayer(engine, scenario, mode=mode, speed=speed, serial=serial, live=kit)
    try:
        player.start()
        await player.wait()
    finally:
        player.cancel()
        await engine.shutdown()
    return lines, player


def cmd_record(args: argparse.Namespace) -> int:
    import asyncio
    from pathlib import Path

    from chorus import events
    from chorus.config import load_settings
    from chorus.scenarios import load_scenario
    from chorus.sim import invariants, metrics

    name = args.scenario_opt or args.scenario
    if not name:
        print("chorus record: name a scenario", file=sys.stderr)
        return 2
    scenario = load_scenario(name)
    tag = args.tag or ("serial" if args.serial and args.mode == "mock" else args.mode)
    settings = load_settings()

    async def run() -> tuple[list[str], Any]:
        kit = None
        if args.mode == "live":
            from chorus import live
            from chorus.player import LiveKit

            status = await live.probe(settings)
            print(status.detail)
            if not status.available:
                raise SystemExit(1)
            kit = LiveKit.create(settings)
        try:
            return await record_run(scenario, args.mode, speed=args.speed, serial=args.serial, settings=settings, kit=kit)
        finally:
            if kit is not None:
                await kit.close()

    lines, player = asyncio.run(run())
    out = Path(args.out) / f"{scenario.name}.{tag}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    trace = [events.parse(line) for line in lines]
    violations = invariants.check(trace, args.mode, scenario, player.bindings)
    print(f"== {scenario.name} ({args.mode}{', serial' if args.serial else ''}): {len(lines)} events -> {out}")
    print(f"   finished: {player.finished_reason}\n")
    print(transcript(trace))
    print("\n-- gate verdicts")
    print(verdict_table(trace))
    print("\n-- metrics")
    print(metrics.format_metrics(metrics.compute(trace)))
    print("\n-- violations")
    print("\n".join(str(v) for v in violations) if violations else "none")
    return 1 if violations or player.finished_reason != "quiescent" else 0


def _add_record(sub: Any) -> None:
    p = sub.add_parser("record", help="run a scenario on the server engine and write a trace")
    p.add_argument("scenario", nargs="?")
    p.add_argument("--scenario", dest="scenario_opt", metavar="NAME")
    p.add_argument("--mode", default="mock", choices=["mock", "live"])
    p.add_argument("--tag", default=None, help="trace name suffix (default: the mode, or 'serial')")
    p.add_argument("--serial", action="store_true", help="one work slot: the serial baseline")
    p.add_argument("--speed", type=float, default=1.0, help="mock runs only")
    p.add_argument("--out", default="traces", help="directory for <scenario>.<tag>.jsonl")
    p.set_defaults(func=cmd_record)


# ---- eval-router ----


def cmd_eval_router(args: argparse.Namespace) -> int:
    from chorus import evals

    argv = ["--cases", args.cases, "--out", args.out, "--concurrency", str(args.concurrency)]
    if args.note:
        argv += ["--note", args.note]
    if args.no_write:
        argv.append("--no-write")
    return evals.main(argv)


def _add_eval_router(sub: Any) -> None:
    p = sub.add_parser("eval-router", help="run the router evals against the real model")
    p.add_argument("--cases", default="evals/router_cases.jsonl")
    p.add_argument("--out", default="evals/results.md")
    p.add_argument("--concurrency", type=int, default=6)
    p.add_argument("--note", default="")
    p.add_argument("--no-write", action="store_true")
    p.set_defaults(func=cmd_eval_router)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="chorus", description="Chorus: a concurrent group chat agent.")
    sub = parser.add_subparsers(dest="command", required=True)
    for add in (_add_serve, _add_sim, _add_fuzz, _add_record, _add_eval_router, _add_export_schema):
        add(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    code: int = args.func(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
