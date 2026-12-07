"""Random scenario generator and the fuzz loop (spec 8.5).

The generator knows each message's intent and writes it as the oracle label, and only
produces labels that survive validation (amendments and follow-ups target requests it
knows are active; cancels come from the requester)."""
from __future__ import annotations

import random
import traceback
from dataclasses import dataclass, field
from typing import Any

from chorus.scenarios import Scenario, parse_scenario
from chorus.sim import invariants, metrics, runner

PEOPLE = ["Alice", "Bob", "Carol", "Dave", "Erin", "Frank"]
ASSETS = ["BTC", "ETH", "SOL", "AVAX", "DOGE"]
NEW_TEXTS = ["what's {a} trading at?", "summarize {a} price action this week", "{a} volatility this month?"]
AMEND_TEXTS = ["make it the last 30 days", "hourly, not daily", "include {a} too", "actually do {a} instead"]
FOLLOW_TEXTS = ["and the same for {a}", "same for {a}", "now compare that with {a}"]
CHATTER_TEXTS = ["lol", "just open the app", "{a} is going to zero", "who's long {a}?", "brb", "classic"]
CANCEL_TEXTS = ["never mind", "cancel that", "forget it", "scrap that"]
MAX_AMENDS_PER_REQUEST = 8
MAX_KILLS = 2  # AGENT_RESTARTS: a third crash of the same request would fail it (I11)


def generate(seed: int) -> Scenario:
    rng = random.Random(seed)
    people = PEOPLE[: rng.randint(2, 6)]
    n = rng.randint(5, 40)
    duration = rng.uniform(10.0, 60.0)
    times = sorted(round(rng.uniform(0.0, duration), 3) for _ in range(n))
    slow_router = rng.random() < 0.6

    messages: list[dict[str, Any]] = []
    work: dict[str, dict[str, list[float]]] = {}
    latency: dict[str, float] = {}
    active: list[dict[str, Any]] = []  # requests the generator knows are active: {id, requester, amends}

    def steps(lo: int, hi: int, top: float) -> list[float]:
        return [round(rng.uniform(0.1, top), 2) for _ in range(rng.randint(lo, hi))]

    def new_request(mid: str, sender: str) -> None:
        active.append({"id": mid, "requester": sender, "amends": 0})
        work[mid] = {"steps": steps(1, 3, 3.0), "refold_steps": steps(1, 1, 1.0)}

    for i, at in enumerate(times):
        mid = f"m{i + 1}"
        sender = rng.choice(people)
        asset = rng.choice(ASSETS)
        roll = rng.random()
        msg: dict[str, Any] = {"id": mid, "at": at, "from": sender}
        amendable = [r for r in active if r["amends"] < MAX_AMENDS_PER_REQUEST]
        if not active or roll < 0.30:
            msg["text"] = "@agent " + rng.choice(NEW_TEXTS).format(a=asset)
            msg["expect"] = {"kind": "NEW"}
            new_request(mid, sender)
        elif roll < 0.52 and amendable:
            target = rng.choice(amendable)
            target["amends"] += 1
            msg["text"] = rng.choice(AMEND_TEXTS).format(a=asset)
            msg["expect"] = {"kind": "AMEND", "target": target["id"]}
            if rng.random() < 0.5:
                msg["reply_to"] = target["id"]
            if rng.random() < 0.08:
                msg["expect"]["confidence"] = 0.3  # takes the non-destructive default instead
                target["amends"] -= 1
        elif roll < 0.70:
            target = rng.choice(active)
            msg["text"] = rng.choice(FOLLOW_TEXTS).format(a=asset)
            msg["expect"] = {"kind": "FOLLOW_UP", "target": target["id"]}
            if rng.random() < 0.3:
                msg["reply_to"] = target["id"]
            new_request(mid, sender)
        elif roll < 0.78:
            target = rng.choice(active)
            msg["from"] = target["requester"]
            msg["text"] = rng.choice(CANCEL_TEXTS)
            msg["reply_to"] = target["id"]
            msg["expect"] = {"kind": "CANCEL", "target": target["id"]}
            active.remove(target)
        else:
            msg["text"] = rng.choice(CHATTER_TEXTS).format(a=asset)
            msg["expect"] = {"kind": "CHATTER"}
        if slow_router and rng.random() < 0.7:
            latency[mid] = round(rng.uniform(0.0, 0.4), 3)
        messages.append(msg)

    overrides: dict[str, Any] = {}
    if rng.random() < 0.35:
        overrides["KEEP_ALIVE_S"] = round(rng.uniform(0.5, 6.0), 2)
    if rng.random() < 0.35:
        overrides["MAX_ACTIVE_THREADS_PER_CHAT"] = rng.randint(1, 3)
    kills: list[dict[str, Any]] = []
    if work and rng.random() < 0.4:
        for _ in range(rng.randint(1, MAX_KILLS)):
            kills.append({"at": round(rng.uniform(0.0, duration + 5.0), 3), "request": rng.choice(sorted(work))})
        kills.sort(key=lambda k: k["at"])
    return parse_scenario(
        {
            "name": f"fuzz_{seed}",
            "description": f"Random scenario from seed {seed}.",
            "people": people,
            "overrides": overrides,
            "messages": messages,
            "kills": kills,
            "mock": {"router_latency_by_message": latency, "work": work},
        }
    )


@dataclass
class Failure:
    seed: int
    lines: list[str]
    scenario_yaml: str


@dataclass
class Stats:
    seeds: int = 0
    events: int = 0
    messages: int = 0
    requests: int = 0
    replies: int = 0
    stale: int = 0
    corrections: int = 0
    folds: int = 0
    crashes: int = 0
    retires: int = 0
    defaults: int = 0
    verdicts: dict[str, int] = field(default_factory=dict)

    def add(self, events: list[Any]) -> None:
        m = metrics.compute(events)
        self.seeds += 1
        self.events += len(events)
        self.messages += m.classified
        self.requests += m.requests
        self.replies += m.replies
        self.stale += m.stale_verdicts
        self.corrections += m.corrections
        self.folds += m.folds
        self.defaults += m.classified_by_method.get("default", 0)
        for e in events:
            if e.type == "agent_crashed":
                self.crashes += 1
            elif e.type == "agent_retired":
                self.retires += 1
            elif e.type == "gate_verdict":
                self.verdicts[e.payload.verdict] = self.verdicts.get(e.payload.verdict, 0) + 1

    def summary(self) -> str:
        verdicts = ", ".join(f"{k}={v}" for k, v in sorted(self.verdicts.items()))
        return (
            f"  {self.events} events, {self.messages} messages, {self.requests} requests, {self.replies} replies\n"
            f"  gate verdicts: {verdicts}\n"
            f"  {self.corrections} corrections, {self.folds} folds, {self.crashes} agent crashes, "
            f"{self.retires} retirements, {self.defaults} default classifications"
        )


def run_seed(seed: int, stats: Stats | None = None) -> Failure | None:
    """Generate, run and check one seed. None if it is clean."""
    scenario = generate(seed)
    try:
        result = runner.run_scenario(scenario, seed)
    except Exception:  # noqa: BLE001 - any crash of the run is a fuzz failure
        return Failure(seed, ["the run raised:"] + traceback.format_exc().splitlines(), scenario.to_yaml())
    violations = invariants.check(result.events, "sim", scenario, result.bindings)
    if stats is not None:
        stats.add(result.events)
    if violations:
        return Failure(seed, [str(v) for v in violations], scenario.to_yaml())
    return None
