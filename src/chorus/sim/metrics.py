"""Run metrics (spec 8.9): latency to first reply, the serial baseline, counts."""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Metrics:
    requests: int = 0
    answered: int = 0
    first_reply_s: dict[str, float] = field(default_factory=dict)  # request id -> seconds to first answer
    median_first_reply_s: float | None = None
    p95_first_reply_s: float | None = None
    duration_s: float = 0.0
    replies: int = 0
    stale_verdicts: int = 0
    corrections: int = 0
    folds: int = 0
    classified: int = 0
    classified_by_method: dict[str, int] = field(default_factory=dict)
    classified_without_model: float | None = None  # share of messages settled with no model call

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def median(xs: list[float]) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def percentile(xs: list[float], p: float) -> float | None:
    """Nearest-rank percentile."""
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, math.ceil(p / 100.0 * len(s)) - 1))]


def compute(events: list[Any]) -> Metrics:
    """Pure function over a trace (event objects)."""
    m = Metrics()
    created: dict[str, float] = {}
    t_first: float | None = None
    for e in events:
        if t_first is None:
            t_first = e.t
        m.duration_s = round(e.t - t_first, 6)
        typ = e.type
        if typ == "request_created":
            created[e.payload.request.id] = e.t
        elif typ == "reply_posted":
            m.replies += 1
            rid = e.payload.message.request_id
            if e.payload.kind == "answer" and rid in created and rid not in m.first_reply_s:
                m.first_reply_s[rid] = round(e.t - created[rid], 6)
            elif e.payload.kind == "correction":
                m.corrections += 1
        elif typ == "gate_verdict" and e.payload.verdict == "stale":
            m.stale_verdicts += 1
        elif typ == "agent_folded":
            m.folds += 1
        elif typ == "message_classified":
            m.classified += 1
            m.classified_by_method[e.payload.method] = m.classified_by_method.get(e.payload.method, 0) + 1
    m.requests = len(created)
    m.answered = len(m.first_reply_s)
    lat = list(m.first_reply_s.values())
    med, p95 = median(lat), percentile(lat, 95)
    m.median_first_reply_s = round(med, 6) if med is not None else None
    m.p95_first_reply_s = round(p95, 6) if p95 is not None else None
    if m.classified:
        m.classified_without_model = round(1.0 - m.classified_by_method.get("model", 0) / m.classified, 4)
    return m


def baselines(scenario: Any, seed: int = 0) -> tuple[Metrics, Metrics]:
    """(serial, concurrent) metrics for a scenario, each from one simulator run. Serial is
    the same code with MAX_ACTIVE_THREADS_PER_CHAT = 1. Call outside a running event loop
    (or in a worker thread): the simulator runs its own virtual-time loop."""
    from chorus.sim import runner

    concurrent = compute(runner.run(scenario, seed))
    serial = compute(runner.run(scenario, seed, {"MAX_ACTIVE_THREADS_PER_CHAT": 1}))
    return serial, concurrent


def format_metrics(m: Metrics, serial: Metrics | None = None) -> str:
    def s(x: float | None) -> str:
        return "-" if x is None else f"{x:.2f} s"

    lines = [
        f"requests            {m.requests} ({m.answered} answered, {m.replies} replies)",
        f"first reply median  {s(m.median_first_reply_s)}",
        f"first reply p95     {s(m.p95_first_reply_s)}",
    ]
    if serial is not None:
        lines.append(f"serial median       {s(serial.median_first_reply_s)}")
        lines.append(f"serial p95          {s(serial.p95_first_reply_s)}")
        if m.median_first_reply_s and serial.median_first_reply_s:
            lines.append(f"speedup vs serial   {serial.median_first_reply_s / m.median_first_reply_s:.2f}x")
    methods = ", ".join(f"{k}={v}" for k, v in sorted(m.classified_by_method.items())) or "-"
    lines += [
        f"stale refused       {m.stale_verdicts}",
        f"corrections         {m.corrections}",
        f"folds               {m.folds}",
        f"classified          {m.classified} ({methods})",
        f"run length          {m.duration_s:.2f} s",
    ]
    return "\n".join(lines)
