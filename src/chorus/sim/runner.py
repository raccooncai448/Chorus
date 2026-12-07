"""Run a scenario on the virtual loop and return the trace (spec 8.1)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from chorus.agents.harness import Agent
from chorus.agents.mock_brain import MockBrain
from chorus.clock import run_virtual
from chorus.config import sim_settings
from chorus.engine import ChatRuntime, Engine
from chorus.router.classifier import Decision, HeuristicClassifier, OracleClassifier
from chorus.scenarios import Scenario, ScenarioBinding, load_scenario
from chorus.sim import metrics as metrics_mod


@dataclass
class RunResult:
    scenario: Scenario
    seed: int
    overrides: dict[str, Any]
    events: list[Any]
    bindings: dict[str, ScenarioBinding]
    finished_reason: str | None = None  # quiescent | time_cap | None (stopped early)
    rule_shadow: dict[str, list[tuple[int, Decision | None]]] = field(default_factory=dict)
    #: Per chat, the threads holding or waiting for a work slot when the run ended (leak check).
    slots_held: dict[str, list[str]] = field(default_factory=dict)
    slots_waiting: dict[str, list[str]] = field(default_factory=dict)
    _serial: metrics_mod.Metrics | None = None

    def metrics(self) -> metrics_mod.Metrics:
        return metrics_mod.compute(self.events)

    def serial_metrics(self) -> metrics_mod.Metrics:
        """Metrics of the same scenario run with one work slot (cached)."""
        if self._serial is None:
            over = {**self.overrides, "MAX_ACTIVE_THREADS_PER_CHAT": 1}
            self._serial = metrics_mod.compute(run(self.scenario, self.seed, over))
        return self._serial


def mock_factories(bindings: dict[str, ScenarioBinding], speed: float = 1.0) -> tuple[Any, Any]:
    """(classifier_factory, brain_factory) for scenario-driven mock chats. A real-clock
    ScenarioPlayer can use these too: build one ScenarioBinding per chat, keyed by chat id."""

    def classifier_factory(rt: ChatRuntime) -> Any:
        b = bindings.get(rt.chat_id)
        heuristic = HeuristicClassifier(rt.state)
        return OracleClassifier(b, heuristic, speed) if b is not None else heuristic

    def brain_factory(rt: ChatRuntime, agent: Agent) -> Any:
        b = bindings.get(rt.chat_id)
        return MockBrain(rt.state, b.script_for if b is not None else None, speed, name=f"mock_{agent.id}")

    return classifier_factory, brain_factory


async def _run(
    scenario: Scenario,
    seed: int,
    overrides: dict[str, Any],
    db_path: str,
    stop_at: float | None,
    recover: bool,
    shadow_rules: bool,
) -> RunResult:
    settings = sim_settings({**scenario.overrides, **overrides})
    specs = scenario.chat_specs()
    bindings = {c.id: ScenarioBinding(scenario, c, c.id) for c in specs}
    classifier_factory, brain_factory = mock_factories(bindings)
    engine = Engine(
        settings, mode="sim", db_path=db_path,
        classifier_factory=classifier_factory, brain_factory=brain_factory, recover=recover,
    )
    trace: list[Any] = engine.store.events() if recover else []
    dirty = asyncio.Event()

    def on_event(e: Any) -> None:
        trace.append(e)
        dirty.set()

    engine.subscribe(on_event)
    t_start = engine.now()
    if recover:
        for c in specs:
            bindings[c.id].bind_from_messages(list(engine.store.state(c.id).messages.values()))
        engine.recover_chats(rules=False, shadow_rules=shadow_rules)
    for c in specs:
        if c.id not in engine.chats:
            engine.create_chat(c.id, scenario=scenario.name, seed=seed, rules=False, shadow_rules=shadow_rules)

    # The timeline: messages and kills, in time order (file order breaks ties).
    items: list[tuple[float, int, str, str, Any]] = []
    n = 0
    for c in specs:
        for m in c.messages:
            if bindings[c.id].seq_of(m.id) is None:
                items.append((m.at, n, "message", c.id, m))
            n += 1
        for k in c.kills:
            if not recover or k.at > t_start:
                items.append((k.at, n, "kill", c.id, k))
            n += 1
    items.sort(key=lambda it: (it[0], it[1]))
    if stop_at is not None:
        items = [it for it in items if it[0] <= stop_at]
    delivered = [False]

    async def deliver() -> None:
        for at, _, what, chat_id, item in items:
            delay = at - engine.now()
            if delay > 0:
                await asyncio.sleep(delay)
            rt = engine.chats[chat_id]
            b = bindings[chat_id]
            if what == "message":
                reply_to = b.seq_of(item.reply_to) if item.reply_to is not None else None
                msg = rt.post_message(item.sender, item.text, reply_to)
                b.bind(msg.seq, item.id)
            else:
                rid = b.request_id(item.request)
                if rid is not None:
                    rt.kill_thread_agent(rid)
            dirty.set()
        delivered[0] = True
        dirty.set()

    feeder = asyncio.get_running_loop().create_task(deliver())
    cap = max(t_start, 0.0) + scenario.time_cap() if recover else scenario.time_cap()
    reason: str | None = None
    try:
        while True:
            now = engine.now()
            if stop_at is not None and now >= stop_at:
                break
            if delivered[0] and stop_at is None and engine.is_quiescent():
                reason = "quiescent"
                break
            if now >= cap:
                reason = "time_cap"
                break
            dirty.clear()
            limit = min(cap, stop_at) if stop_at is not None else cap
            try:
                await asyncio.wait_for(dirty.wait(), max(limit - now, 0.0))
            except TimeoutError:
                pass
        if reason is not None:
            for rt in engine.chats.values():
                rt.finish_run(reason)
    finally:
        feeder.cancel()
        shadow = {cid: list(rt.router.rule_shadow) for cid, rt in engine.chats.items()}
        held = {cid: list(rt.slots.holders) for cid, rt in engine.chats.items()}
        waiting = {cid: [w[0] for w in rt.slots.waiters] for cid, rt in engine.chats.items()}
        await engine.shutdown()
    return RunResult(scenario, seed, dict(overrides), trace, bindings, reason, shadow, held, waiting)


def run_scenario(
    scenario: Scenario | str,
    seed: int = 0,
    overrides: dict[str, Any] | None = None,
    *,
    db_path: str = ":memory:",
    stop_at: float | None = None,
    recover: bool = False,
    shadow_rules: bool = False,
) -> RunResult:
    """Run on a fresh virtual-time loop. `stop_at` drops the engine at that time with no
    run_finished (a process crash); `recover=True` continues from a file database."""
    sc = load_scenario(scenario) if isinstance(scenario, str) else scenario
    result: RunResult = run_virtual(_run(sc, seed, dict(overrides or {}), db_path, stop_at, recover, shadow_rules))
    return result


def run(scenario: Scenario | str, seed: int = 0, overrides: dict[str, Any] | None = None) -> list[Any]:
    """sim.runner.run(scenario, seed, overrides) -> list[Event]."""
    return run_scenario(scenario, seed, overrides).events
