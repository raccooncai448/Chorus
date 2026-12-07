"""Router evals (spec 8.8): run the labelled cases through the real routing path and report.

Each case goes through exactly what the router worker does: the rules first, then the live
LLMClassifier under ROUTER_TIMEOUT_S, then validation, with the non-destructive default on any
error. The decision that is scored is the one the router would apply.

    uv run python -m chorus.evals                    # needs ANTHROPIC_API_KEY; writes evals/results.md
    chorus.evals.main(argv)                          # entry point for `chorus eval-router`
"""
from __future__ import annotations

import argparse
import asyncio
import datetime
import json
import statistics
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from chorus.config import Settings, load_settings
from chorus.ingest import mentions_assistant
from chorus.router import rules
from chorus.router.classifier import Classifier, Decision, Kind, default_decision, validate
from chorus.state import ChatState, Message, Request, Turn

KINDS = [k.value for k in Kind]
DESTRUCTIVE = ("AMEND", "CANCEL")
NOW = 1000.0  # the instant every case is judged at; candidate ages are relative to it
CHAT = "eval"
DEFAULT_CASES = Path("evals/router_cases.jsonl")
DEFAULT_OUT = Path("evals/results.md")
TARGET_ACCURACY = 0.85
TARGET_DESTRUCTIVE = 2


# ---- cases ----


@dataclass
class Case:
    id: str
    source: str
    note: str
    state: ChatState
    cands: list[Request]
    recent: list[Message]
    msg: Message
    expect_kind: str
    expect_targets: list[str]  # acceptable labels; empty when the kind takes no target
    labels: dict[str, str]  # request id -> label


def _mentions(text: str) -> bool:
    return mentions_assistant(text)


def build_case(raw: dict[str, Any]) -> Case:
    """Turn one JSONL row into the objects the router would hold at that moment."""
    state = ChatState(chat_id=CHAT)
    ids: dict[str, str] = {}
    cands: list[Request] = []
    for c in raw["candidates"]:
        turns = [Turn(**t) for t in c["turns"]]
        rid = f"{CHAT}:{turns[0].seq}"
        ids[c["label"]] = rid
        phase = c.get("phase", "working")
        version = turns[-1].seq
        answered = phase == "answered"
        emitted = version if answered else (turns[0].seq if phase == "correcting" else None)
        t = NOW - float(c.get("idle_s", 0))
        cands.append(
            Request(
                id=rid,
                label=c["label"],
                chat_id=CHAT,
                thread_id=rid,
                origin_seq=turns[0].seq,
                requester=c["requester"],
                turns=turns,
                version=version,
                emitted=emitted,
                last_reply_seq=c.get("last_reply_seq"),
                status="active",
                phase=phase,
                settled=answered,
                created_t=t,
                started_t=t,
                updated_t=t,
            )
        )
    for r in cands:
        state.requests[r.id] = r

    def message(m: dict[str, Any], t: float) -> Message:
        is_agent = m["sender"] == "agent"
        return Message(
            chat_id=CHAT,
            seq=m["seq"],
            sender=m["sender"],
            is_agent=is_agent,
            text=m["text"],
            reply_to=m.get("reply_to"),
            mentions_agent=not is_agent and _mentions(m["text"]),
            request_id=ids.get(m.get("agent_for", "")) if is_agent else None,
            reply_kind=m.get("reply_kind") if is_agent else None,
            t=t,
        )

    recent = [message(m, NOW - 1.0) for m in raw["recent"]]
    msg = message(raw["message"], NOW)
    for m in [*recent, msg]:
        state.messages[m.seq] = m
    state.last_inbound_seq = msg.seq
    state.next_seq = msg.seq + 1

    expect = raw["expect"]
    targets = [expect["target"], *expect.get("accept_targets", [])] if expect.get("target") else []
    unknown = [t for t in targets if t not in ids]
    if unknown:
        raise ValueError(f"case {raw['id']}: expected target {unknown} is not a candidate")
    return Case(
        id=raw["id"],
        source=raw.get("source", "hand"),
        note=raw.get("note", ""),
        state=state,
        cands=cands,
        recent=recent,
        msg=msg,
        expect_kind=Kind(expect["kind"]).value,
        expect_targets=targets,
        labels={rid: label for label, rid in ids.items()},
    )


def load_cases(path: Path) -> list[Case]:
    with path.open(encoding="utf-8") as f:
        return [build_case(json.loads(line)) for line in f if line.strip()]


# ---- running ----


@dataclass
class Outcome:
    case: Case
    kind: str
    target: str | None  # label
    method: str  # rule | model | default
    confidence: float
    reason: str
    raw_kind: str | None  # the model's own answer before validation, if it was asked and answered
    raw_target: str | None
    latency_s: float | None  # model calls only
    error: str | None

    @property
    def correct(self) -> bool:
        return _matches(self.case, self.kind, self.target)

    @property
    def destructive(self) -> bool:
        return self.kind in DESTRUCTIVE and not self.correct

    @property
    def raw_destructive(self) -> bool:
        return self.raw_kind in DESTRUCTIVE and not _matches(self.case, self.raw_kind or "", self.raw_target)


def _matches(case: Case, kind: str, target: str | None) -> bool:
    if kind != case.expect_kind:
        return False
    return not case.expect_targets or target in case.expect_targets


async def route(case: Case, classifier: Classifier, settings: Settings) -> Outcome:
    """The router worker's decision path (spec 5.2), without apply."""
    msg, cands, state = case.msg, case.cands, case.state
    raw: Decision | None = None
    latency: float | None = None
    error: str | None = None
    try:
        d = rules.classify(msg, cands, state, settings, NOW)
        if d is None:
            started = time.perf_counter()
            try:
                raw = await asyncio.wait_for(classifier.classify(msg, cands, case.recent), settings.ROUTER_TIMEOUT_S)
            finally:
                latency = time.perf_counter() - started
            d = raw
        d = validate(d, msg, cands, state, settings)
    except Exception as e:  # noqa: BLE001 - the router turns any failure into the default
        error = repr(e)[:200]
        d = default_decision(msg, cands, None, error, state)
    label = case.labels.get(d.target or "")
    return Outcome(
        case=case,
        kind=d.kind.value,
        target=label,
        method=d.method,
        confidence=d.confidence,
        reason=d.reason,
        raw_kind=raw.kind.value if raw else None,
        raw_target=case.labels.get(raw.target or "") if raw else None,
        latency_s=latency,
        error=error,
    )


async def run_cases(
    cases: list[Case], classifier: Classifier, settings: Settings, concurrency: int = 6
) -> list[Outcome]:
    gate = asyncio.Semaphore(concurrency)

    async def one(c: Case) -> Outcome:
        async with gate:
            return await route(c, classifier, settings)

    return list(await asyncio.gather(*(one(c) for c in cases)))


# ---- reporting ----


def _pct(n: int, d: int) -> str:
    return f"{100 * n / d:.1f}%" if d else "n/a"


def _fmt(kind: str, target: str | None) -> str:
    return f"{kind}({target})" if target else kind


def summarize(outcomes: list[Outcome]) -> dict[str, Any]:
    total = len(outcomes)
    lat = sorted(o.latency_s for o in outcomes if o.latency_s is not None)
    return {
        "total": total,
        "correct": sum(o.correct for o in outcomes),
        "accuracy": sum(o.correct for o in outcomes) / total if total else 0.0,
        "destructive": sum(o.destructive for o in outcomes),
        "raw_destructive": sum(o.raw_destructive for o in outcomes),
        "by_method": {m: sum(o.method == m for o in outcomes) for m in ("rule", "model", "default")},
        "rule_share": sum(o.method == "rule" for o in outcomes) / total if total else 0.0,
        "model_calls": len(lat),
        "median_latency_s": statistics.median(lat) if lat else None,
        "p95_latency_s": lat[min(len(lat) - 1, int(0.95 * len(lat)))] if lat else None,
        "errors": sum(o.error is not None for o in outcomes),
    }


def render_report(outcomes: list[Outcome], settings: Settings, cases_path: Path, note: str = "") -> str:
    s = summarize(outcomes)
    total = s["total"]
    met = s["accuracy"] >= TARGET_ACCURACY and s["destructive"] <= TARGET_DESTRUCTIVE
    out: list[str] = [
        "# Router eval results",
        "",
        (
            f"Generated by `chorus eval-router` (`chorus.evals`) on {datetime.date.today().isoformat()} "
            "from a live run. Do not edit by hand."
        ),
        "",
        f"- Router model: `{settings.ROUTER_MODEL}`",
        f"- Cases: {total} from `{cases_path}`",
        (
            "- Path scored: rules, then the live classifier, then validation and the non-destructive default, "
            "as in the router worker. A case is correct when the applied kind matches and, for AMEND, "
            "FOLLOW_UP and CANCEL, the target does too."
        ),
    ]
    if note:
        out.append(f"- Run note: {note}")
    med = f"{s['median_latency_s']:.2f} s" if s["median_latency_s"] is not None else "n/a"
    p95 = f"{s['p95_latency_s']:.2f} s" if s["p95_latency_s"] is not None else "n/a"
    out += [
        "",
        "## Summary",
        "",
        "| Measure | Result | Target |",
        "| --- | --- | --- |",
        f"| Accuracy | {s['correct']}/{total} ({_pct(s['correct'], total)}) | at least {TARGET_ACCURACY:.0%} |",
        f"| Destructive errors (wrongly applied AMEND or CANCEL) | {s['destructive']} | at most {TARGET_DESTRUCTIVE} |",
        f"| Settled by rules | {s['by_method']['rule']}/{total} ({_pct(s['by_method']['rule'], total)}) | |",
        f"| Settled by the model | {s['by_method']['model']}/{total} | |",
        f"| Fell to the default (low confidence, invalid or error) | {s['by_method']['default']}/{total} | |",
        f"| Model calls | {s['model_calls']} (errors or timeouts: {s['errors']}) | |",
        f"| Median classifier latency | {med} (p95 {p95}) | |",
        f"| Destructive answers from the model before validation | {s['raw_destructive']} | |",
        "",
        f"Target {'met' if met else 'NOT met'}.",
        "",
        "## Accuracy by expected kind",
        "",
        "| Kind | Correct | Cases | Accuracy |",
        "| --- | --- | --- | --- |",
    ]
    for k in KINDS:
        rows = [o for o in outcomes if o.case.expect_kind == k]
        out.append(f"| {k} | {sum(o.correct for o in rows)} | {len(rows)} | {_pct(sum(o.correct for o in rows), len(rows))} |")

    out += ["", "## Accuracy by source and by method", "", "| Slice | Correct | Cases | Accuracy |", "| --- | --- | --- | --- |"]
    slices: list[tuple[str, list[Outcome]]] = [
        ("Derived from scenario labels", [o for o in outcomes if o.case.source.startswith("scenario:")]),
        ("Hand-written", [o for o in outcomes if not o.case.source.startswith("scenario:")]),
        ("Settled by rules", [o for o in outcomes if o.method == "rule"]),
        ("Reached the model", [o for o in outcomes if o.method != "rule"]),
    ]
    for name, rows in slices:
        out.append(f"| {name} | {sum(o.correct for o in rows)} | {len(rows)} | {_pct(sum(o.correct for o in rows), len(rows))} |")

    out += ["", "## Confusion matrix", "", "Rows are the expected kind, columns the applied kind.", ""]
    out.append("| expected \\ applied | " + " | ".join(KINDS) + " |")
    out.append("| --- | " + " | ".join("---" for _ in KINDS) + " |")
    for k in KINDS:
        counts = [sum(o.case.expect_kind == k and o.kind == j for o in outcomes) for j in KINDS]
        out.append(f"| {k} | " + " | ".join(str(c) for c in counts) + " |")

    cats: dict[str, list[Outcome]] = {}
    for o in outcomes:
        if not o.case.source.startswith("scenario:"):
            cats.setdefault(o.case.source.split(":", 1)[-1], []).append(o)
    out += ["", "## Hand-written categories", "", "| Category | Correct | Cases |", "| --- | --- | --- |"]
    for name in sorted(cats):
        out.append(f"| {name} | {sum(o.correct for o in cats[name])} | {len(cats[name])} |")

    misses = [o for o in outcomes if not o.correct]
    out += ["", f"## Misses ({len(misses)})", ""]
    if misses:
        out += ["| Case | Message | Expected | Applied | Method | Destructive | Why |", "| --- | --- | --- | --- | --- | --- | --- |"]
        for o in misses:
            c = o.case
            expected = _fmt(c.expect_kind, c.expect_targets[0] if c.expect_targets else None)
            why = (o.error or o.reason).replace("|", "/")
            if c.note:
                why += f" Case note: {c.note}"
            text = c.msg.text.replace("|", "/")
            out.append(
                f"| {c.id} | {c.msg.sender}: {text} | {expected} | {_fmt(o.kind, o.target)} | {o.method} | "
                f"{'yes' if o.destructive else 'no'} | {why} |"
            )
    else:
        out.append("None.")
    return "\n".join(out) + "\n"


# ---- entry point ----


def main(argv: list[str] | None = None) -> int:
    """`chorus eval-router`. Returns 0 when the run completed (whether or not the target was met),
    1 when it could not run."""
    parser = argparse.ArgumentParser(prog="chorus eval-router", description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--note", default="", help="a line recorded in the report, e.g. the prompt round")
    parser.add_argument("--no-write", action="store_true", help="print the report without writing it")
    args = parser.parse_args(argv)

    settings = load_settings()
    if not settings.ANTHROPIC_API_KEY:
        print("eval-router needs ANTHROPIC_API_KEY (in .env or the environment).")
        return 1
    cases = load_cases(args.cases)

    async def run() -> list[Outcome]:
        from chorus.live import make_classifier, make_client

        client = make_client(settings)
        try:
            return await run_cases(cases, make_classifier(settings, client), settings, args.concurrency)
        finally:
            await client.close()

    outcomes = asyncio.run(run())
    report = render_report(outcomes, settings, args.cases, args.note)
    if not args.no_write:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report, encoding="utf-8")
    s = summarize(outcomes)
    print(report)
    print(
        f"accuracy {s['correct']}/{s['total']} ({_pct(s['correct'], s['total'])}), destructive {s['destructive']}, "
        f"rules {s['by_method']['rule']}, model {s['by_method']['model']}, default {s['by_method']['default']}"
        + ("" if args.no_write else f"; wrote {args.out}")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
