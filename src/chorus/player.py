"""ScenarioPlayer: plays a scenario onto chats of a running engine, on the real clock (spec 7, 10.1).

The simulator's runner does the same job on the virtual loop. Here the engine is the server's
(or `chorus record`'s), the clock is real, and there are two timing modes:

- mock: every message and kill is sent at `at / speed` seconds after the start; `speed` also
  divides the mock step durations (not the scripted router latency).
- live: a message or kill with `live_after` is sent `delay` seconds after the nth matching
  event (type, request, optionally tool); the rest are sent at `at`. `speed` is ignored.

When everything is delivered and every chat is quiescent the player emits run_finished.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from chorus.agents.harness import Agent
from chorus.agents.mock_brain import MockBrain
from chorus.config import Settings
from chorus.engine import ChatRuntime, Engine
from chorus.router.classifier import Classifier, HeuristicClassifier, OracleClassifier
from chorus.scenarios import ChatSpec, Kill, LiveAfter, Scenario, ScenarioBinding, ScenarioMessage

#: A live run that has not reached quiescence this long after its last scripted time is
#: closed with run_finished(reason='time_cap').
LIVE_CAP_EXTRA_S = 300.0


@dataclass
class LiveKit:
    """What a live chat needs: one shared client and classifier; a brain per agent."""

    settings: Settings
    client: Any
    classifier: Classifier

    @classmethod
    def create(cls, settings: Settings) -> LiveKit:
        from chorus import live

        client = live.make_client(settings)
        return cls(settings, client, live.make_classifier(settings, client))

    def classifier_factory(self, rt: ChatRuntime) -> Classifier:
        if not hasattr(self.classifier, "answer_for"):
            return self.classifier
        import copy

        def answer_for(r: Any) -> str | None:
            m = rt.state.messages.get(r.last_reply_seq) if r.last_reply_seq is not None else None
            return m.text if m is not None else None

        bound = copy.copy(self.classifier)  # same client and prompt; sees this chat's answers
        bound.answer_for = answer_for
        return bound  # type: ignore[no-any-return]

    def brain_factory(self, rt: ChatRuntime, agent: Agent) -> Any:
        from chorus import live

        return live.make_brain(rt.settings, self.client, toolbox=rt.toolbox)

    @property
    def tool_runner(self) -> Any:
        from chorus import live

        return live.run_tool

    def chat_kwargs(self) -> dict[str, Any]:
        """Keyword arguments for Engine.create_chat / recover_chats for a live chat."""
        return {
            "classifier_factory": self.classifier_factory,
            "brain_factory": self.brain_factory,
            "tool_runner": self.tool_runner,
        }

    async def close(self) -> None:
        close = getattr(self.client, "close", None)
        if close is not None:
            await close()


def event_request_id(e: Any) -> str | None:
    """The request an event is about, if any."""
    p = e.payload
    rid = getattr(p, "request_id", None)
    if rid is not None:
        return str(rid)
    r = getattr(p, "request", None)
    if r is not None:
        return str(r.id)
    m = getattr(p, "message", None)
    return getattr(m, "request_id", None) if m is not None else None


@dataclass
class _Item:
    order: int
    chat_id: str
    what: str  # 'message' | 'kill'
    spec: Any  # ScenarioMessage | Kill
    at: float
    trigger: LiveAfter | None = None
    seen: int = 0  # matching events so far
    fired: asyncio.Event | None = None
    delivered: bool = False


class ScenarioPlayer:
    def __init__(
        self,
        engine: Engine,
        scenario: Scenario,
        *,
        mode: str = "mock",
        speed: float = 1.0,
        serial: bool = False,
        overrides: dict[str, Any] | None = None,
        live: LiveKit | None = None,
        brain_factory: Any = None,
        time_cap_s: float | None = None,
    ) -> None:
        """`mode` is 'mock' or 'live'. A live run needs `live` (a LiveKit), or a `brain_factory`
        to stand in for the model (tests); with neither, the scripted MockBrain is used."""
        if mode not in ("mock", "live"):
            raise ValueError("mode must be 'mock' or 'live'")
        if speed <= 0:
            raise ValueError("speed must be positive")
        self.engine = engine
        self.scenario = scenario
        self.mode = mode
        self.speed = float(speed) if mode == "mock" else 1.0
        self.live = live
        self._brain_factory = brain_factory
        over: dict[str, Any] = dict(scenario.overrides)
        if mode == "live":
            over.update(scenario.live.overrides)
        over.update(overrides or {})
        if serial:
            over["MAX_ACTIVE_THREADS_PER_CHAT"] = 1
        self.overrides = over
        self.bindings: dict[str, ScenarioBinding] = {}  # by chat id
        self.chats: list[ChatRuntime] = []
        self.finished_reason: str | None = None
        self.task: asyncio.Task[None] | None = None
        self._items: list[_Item] = []
        self._dirty = asyncio.Event()
        self._unsubscribe: list[Any] = []
        self._t0 = 0.0
        if time_cap_s is None:
            time_cap_s = scenario.time_cap() / self.speed + (LIVE_CAP_EXTRA_S if mode == "live" else 30.0)
        self.time_cap_s = time_cap_s

    # ---- setup ----

    @property
    def chat_id(self) -> str:
        return self.chats[0].chat_id

    def _create_chat(self, spec: ChatSpec) -> ChatRuntime:
        scenario, speed = self.scenario, self.speed
        made: dict[str, ScenarioBinding] = {}

        def binding(rt: ChatRuntime) -> ScenarioBinding:
            if "b" not in made:
                made["b"] = ScenarioBinding(scenario, spec, rt.chat_id)
            return made["b"]

        def mock_classifier(rt: ChatRuntime) -> Classifier:
            # The scripted router latency is not divided by the speed: it is the window the
            # stale race needs, and a few milliseconds of real-clock jitter would close it.
            return OracleClassifier(binding(rt), HeuristicClassifier(rt.state), 1.0)

        def mock_brain(rt: ChatRuntime, agent: Agent) -> Any:
            return MockBrain(rt.state, binding(rt).script_for, speed, name=f"mock_{agent.id}")

        kwargs: dict[str, Any] = {"overrides": self.overrides, "mode": self.mode, "scenario": scenario.name}
        if self.mode == "mock":
            kwargs.update(classifier_factory=mock_classifier, brain_factory=mock_brain, rules=False)
        else:
            kit = self.live
            oracle = scenario.live.router == "oracle"
            if kit is not None:
                kwargs.update(kit.chat_kwargs())
                if oracle:
                    fallback = kit.classifier
                    kwargs["classifier_factory"] = lambda rt: OracleClassifier(binding(rt), fallback)
            else:
                kwargs["classifier_factory"] = mock_classifier
                kwargs["brain_factory"] = mock_brain
            if self._brain_factory is not None:
                kwargs["brain_factory"] = self._brain_factory
            # Rules run before the model; with the oracle (or no model) the labels decide alone.
            kwargs["rules"] = kit is not None and not oracle
        rt = self.engine.create_chat(**kwargs)
        self.bindings[rt.chat_id] = binding(rt)
        return rt

    def start(self) -> list[ChatRuntime]:
        """Create the chats (run_started is emitted for each) and start playing. Synchronous,
        so the caller can return the chat id at once."""
        n = 0
        for spec in self.scenario.chat_specs():
            rt = self._create_chat(spec)
            self.chats.append(rt)
            entries: list[tuple[str, ScenarioMessage | Kill]] = [("message", m) for m in spec.messages]
            entries += [("kill", k) for k in spec.kills]
            for what, item in entries:
                trigger = item.live_after if self.mode == "live" else None
                it = _Item(n, rt.chat_id, what, item, item.at / self.speed, trigger)
                if trigger is not None:
                    it.fired = asyncio.Event()
                self._items.append(it)
                n += 1
            self._unsubscribe.append(self.engine.subscribe(self._on_event, rt.chat_id))
        self._t0 = self.engine.now()
        self.task = asyncio.get_running_loop().create_task(self._play(), name=f"player/{self.scenario.name}")
        return self.chats

    async def wait(self) -> str | None:
        """Wait for the run to finish; returns the run_finished reason."""
        if self.task is not None:
            await self.task
        return self.finished_reason

    def cancel(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()

    # ---- playing ----

    def _on_event(self, e: Any) -> None:
        """Store subscriber: counts trigger matches. Must not emit."""
        b = self.bindings.get(e.chat_id)
        if b is not None:
            rid = event_request_id(e)
            for it in self._items:
                tr = it.trigger
                if tr is None or it.fired is None or it.fired.is_set() or it.chat_id != e.chat_id:
                    continue
                if e.type != tr.event or rid is None or rid != b.request_id(tr.request):
                    continue
                if tr.tool is not None and getattr(e.payload, "tool", None) != tr.tool:
                    continue
                it.seen += 1
                if it.seen >= tr.nth:
                    it.fired.set()
        self._dirty.set()

    def _deliver(self, it: _Item) -> None:
        if it.delivered:
            return
        it.delivered = True
        rt = self.engine.chats.get(it.chat_id)
        if rt is None or rt.closed:
            return
        b = self.bindings[it.chat_id]
        if it.what == "message":
            m: ScenarioMessage = it.spec
            reply_to = b.seq_of(m.reply_to) if m.reply_to is not None else None
            msg = rt.post_message(m.sender, m.text, reply_to)
            b.bind(msg.seq, m.id)
        else:
            rid = b.request_id(it.spec.request)
            if rid is not None:
                rt.kill_thread_agent(rid)
        self._dirty.set()

    async def _sleep_until(self, t: float) -> None:
        delay = self._t0 + t - self.engine.now()
        if delay > 0:
            await asyncio.sleep(delay)

    async def _timed(self, items: list[_Item]) -> None:
        for it in sorted(items, key=lambda i: (i.at, i.order)):
            await self._sleep_until(it.at)
            self._deliver(it)

    async def _triggered(self, it: _Item) -> None:
        assert it.fired is not None and it.trigger is not None
        await it.fired.wait()
        if it.trigger.delay > 0 and not it.delivered:
            await asyncio.sleep(it.trigger.delay)
        self._deliver(it)

    def _quiescent(self) -> bool:
        return all(rt.is_quiescent() for rt in self.chats)

    async def _play(self) -> None:
        loop = asyncio.get_running_loop()
        timed = [it for it in self._items if it.trigger is None]
        feeders = [loop.create_task(self._timed(timed))]
        feeders += [loop.create_task(self._triggered(it)) for it in self._items if it.trigger is not None]
        reason: str | None = None
        try:
            while True:
                elapsed = self.engine.now() - self._t0
                waiting = [it for it in self._items if not it.delivered]
                if not waiting and self._quiescent():
                    reason = "quiescent"
                    break
                if elapsed >= self.time_cap_s:
                    reason = "time_cap"
                    break
                if waiting and self._quiescent() and all(it.trigger is not None for it in waiting):
                    stuck = [it for it in waiting if it.fired is not None and not it.fired.is_set()]
                    if len(stuck) == len(waiting):
                        # Nothing is in flight, so the awaited event can no longer happen (the
                        # model took another path). Send the earliest one now.
                        self._deliver(stuck[0])
                        continue
                self._dirty.clear()
                try:
                    await asyncio.wait_for(self._dirty.wait(), min(1.0, max(self.time_cap_s - elapsed, 0.01)))
                except TimeoutError:
                    pass
        finally:
            for f in feeders:
                f.cancel()
            for un in self._unsubscribe:
                un()
            self._unsubscribe = []
        self.finished_reason = reason
        for rt in self.chats:
            if not rt.closed:
                rt.finish_run(reason)
