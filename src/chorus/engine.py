"""Engine (all chats) and ChatRuntime (one chat's tasks and overrides).

The engine code is identical in the simulator, the mock server and the live server. Only
three things are injected: the clock (the event loop: virtual or real), the classifier and
the brain.

    engine = Engine(settings, mode="mock", db_path=":memory:")       # inside a running loop
    rt = engine.create_chat(overrides={"MAX_ACTIVE_THREADS_PER_CHAT": 1})
    msg = engine.post_message(rt.chat_id, "Alice", "@agent what's ETH at?")
    unsubscribe = engine.subscribe(queue.put_nowait, chat_id=rt.chat_id)
    engine.kill_agent(rt.chat_id, "A1")
    await engine.shutdown()
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from chorus import events as ev
from chorus import ingest
from chorus.agents.brain import Brain, ToolRunner
from chorus.agents.harness import Agent
from chorus.agents.mock_brain import MockBrain
from chorus.agents.toolbox import Toolbox
from chorus.clock import Clock
from chorus.config import Settings, load_settings
from chorus.limits import WorkSlots
from chorus.router.classifier import Classifier, HeuristicClassifier
from chorus.router.router import Router
from chorus.sequencer import Sequencer
from chorus.state import Board, ChatState, Message
from chorus.store import EventStore
from chorus.supervisor import Supervisor

ClassifierFactory = Callable[["ChatRuntime"], Classifier]
BrainFactory = Callable[["ChatRuntime", Agent], Brain]


def default_classifier_factory(rt: ChatRuntime) -> Classifier:
    return HeuristicClassifier(rt.state)


def default_brain_factory(rt: ChatRuntime, agent: Agent) -> Brain:
    return MockBrain(rt.state, name=f"mock_{agent.id}")


class ChatRuntime:
    """One chat: its settings, queue, slots, components and tasks."""

    def __init__(
        self,
        engine: Engine,
        chat_id: str,
        settings: Settings,
        mode: str,
        classifier_factory: ClassifierFactory,
        brain_factory: BrainFactory,
        tool_runner: ToolRunner | None,
        rules_enabled: bool,
        shadow_rules: bool = False,
    ) -> None:
        self.engine = engine
        self.chat_id = chat_id
        self.settings = settings
        self.mode = mode
        self.store: EventStore = engine.store
        self.state: ChatState = engine.store.state(chat_id)
        self.board = Board(self.state)
        self.llm_permits: asyncio.Semaphore = engine.llm_permits
        if settings.MAX_CONCURRENT_LLM != engine.settings.MAX_CONCURRENT_LLM:
            self.llm_permits = asyncio.Semaphore(settings.MAX_CONCURRENT_LLM)  # this chat's own override
        self.router_queue: asyncio.Queue[int] = asyncio.Queue()
        self.caught_up = asyncio.Event()
        self.slots = WorkSlots(settings.MAX_ACTIVE_THREADS_PER_CHAT)
        self.agents: dict[str, Agent] = {}
        self.closed = False
        self.rules_enabled = rules_enabled
        self.shadow_rules = shadow_rules
        self.tool_runner = tool_runner
        self.toolbox = Toolbox()  # the tools this chat's agents wrote; dropped with the chat
        self.brain_factory = brain_factory
        self.router = Router(self)
        self.sequencer = Sequencer(self)
        self.supervisor = Supervisor(self)
        self.classifier: Classifier = classifier_factory(self)
        self.router_task: asyncio.Task[Any] | None = None
        self.watchdog_task: asyncio.Task[Any] | None = None
        self.coworkers: Any | None = None  # a CoworkerSim, when the chat has simulated co-workers

    def now(self) -> float:
        return self.engine.clock.now()

    def start(self) -> None:
        self.supervisor.start_router()
        self.watchdog_task = asyncio.get_running_loop().create_task(
            self.supervisor.watchdog(), name=f"{self.chat_id}/watchdog"
        )

    # ---- the public surface ----

    def post_message(self, sender: str, text: str, reply_to: int | None = None, broadcast: bool = False) -> Message:
        """Log a person's message and queue it for the router. Raises ingest.BadMessage."""
        return ingest.post_message(self, sender, text, reply_to, broadcast)

    def kill_agent(self, agent_id: str) -> bool:
        """Cancel an agent's task. False if there is no such running agent."""
        return self.supervisor.kill(agent_id)

    def kill_thread_agent(self, request_id: str) -> bool:
        """Kill the live agent of the thread that `request_id` belongs to, if any."""
        r = self.state.requests.get(request_id)
        if r is None:
            return False
        a = self.board.live_agent(r.thread_id)
        return self.supervisor.kill(a.id) if a is not None else False

    def finish_run(self, reason: str = "quiescent") -> None:
        self.store.emit(ev.make("run_finished", "system", self.chat_id, reason=reason))

    def is_quiescent(self) -> bool:
        """Everything routed, every request settled, every live agent idle."""
        st = self.state
        if st.routed_seq < st.last_inbound_seq:
            return False
        if any(not r.settled for r in st.requests.values()):
            return False
        return all(a.phase == "idle" for a in st.agents.values() if a.live)

    def tasks(self) -> list[asyncio.Task[Any]]:
        out = [t for t in (self.router_task, self.watchdog_task) if t is not None]
        out += [a.task for a in list(self.agents.values()) if a.task is not None]
        sim_task = getattr(self.coworkers, "task", None)
        if sim_task is not None:
            out.append(sim_task)
        return out

    async def stop(self) -> None:
        """Stop this chat's tasks without recording crashes."""
        self.closed = True
        tasks = [t for t in self.tasks() if not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


class Engine:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        mode: str = "mock",
        db_path: str | None = None,
        classifier_factory: ClassifierFactory | None = None,
        brain_factory: BrainFactory | None = None,
        tool_runner: ToolRunner | None = None,
        recover: bool = False,
        loop: asyncio.AbstractEventLoop | None = None,
        wall: Callable[[], str] | None = None,
    ) -> None:
        """Construct inside the event loop that will run the engine (or pass `loop`).

        `mode` is the default for new chats: 'sim' | 'mock' | 'live'. The factories are the
        defaults for new chats; `create_chat` can override them per chat. With `recover=True`
        the database is folded, and `recover_chats()` then restarts every chat found in it."""
        self.settings = settings or load_settings()
        self.mode = mode
        self.classifier_factory = classifier_factory or default_classifier_factory
        self.brain_factory = brain_factory or default_brain_factory
        self.tool_runner = tool_runner
        path = db_path if db_path is not None else self.settings.DB_PATH
        self.store = EventStore(path, wall=wall)
        if recover:
            self.store.rebuild()
        self.clock = Clock(loop or asyncio.get_event_loop(), offset=self.store.max_t())
        self.store.clock = self.clock.now
        self.llm_permits = asyncio.Semaphore(self.settings.MAX_CONCURRENT_LLM)
        self.chats: dict[str, ChatRuntime] = {}
        self._frame_subs: list[tuple[str, Callable[[dict[str, Any]], None]]] = []
        self._chat_counter = len(self.store.states)

    def now(self) -> float:
        return self.clock.now()

    # ---- chats ----

    def create_chat(
        self,
        chat_id: str | None = None,
        *,
        overrides: dict[str, Any] | None = None,
        mode: str | None = None,
        scenario: str | None = None,
        seed: int | None = None,
        classifier_factory: ClassifierFactory | None = None,
        brain_factory: BrainFactory | None = None,
        tool_runner: ToolRunner | None = None,
        rules: bool | None = None,
        shadow_rules: bool = False,
        announce: bool = True,
    ) -> ChatRuntime:
        """Create and start a chat. `overrides` are per-chat settings (spec 5.7). `rules`
        defaults to on in live mode and off otherwise. Emits run_started unless announce=False."""
        if chat_id is None:
            while True:
                self._chat_counter += 1
                chat_id = f"chat{self._chat_counter}"
                if chat_id not in self.chats and chat_id not in self.store.states:
                    break
        if chat_id in self.chats:
            raise ValueError(f"chat {chat_id} already exists")
        if ":" in chat_id:
            raise ValueError("a chat id must not contain ':'")
        mode = mode or self.mode
        settings = self.settings.with_overrides(overrides)
        rt = ChatRuntime(
            self,
            chat_id,
            settings,
            mode,
            classifier_factory or self.classifier_factory,
            brain_factory or self.brain_factory,
            tool_runner if tool_runner is not None else self.tool_runner,
            rules_enabled=(mode == "live") if rules is None else rules,
            shadow_rules=shadow_rules,
        )
        self.chats[chat_id] = rt
        if announce:
            self.store.emit(
                ev.make(
                    "run_started", "system", chat_id,
                    scenario=scenario, mode=mode, seed=seed, config=settings.public(),
                )
            )
        rt.start()
        return rt

    def recover_chats(self, **chat_kwargs: Any) -> list[ChatRuntime]:
        """Process restart (spec 5.5): for every chat in the recovered database, rebuild its
        runtime with the settings and mode it started with, record the lost agents as crashed,
        re-enqueue unrouted messages and reseed threads with unsettled work. `chat_kwargs`
        are passed to create_chat (factories, rules)."""
        out: list[ChatRuntime] = []
        for chat_id in list(self.store.states):
            if chat_id in self.chats:
                continue
            config: dict[str, Any] = {}
            mode: str | None = None
            for row in self.store.rows(chat_id):
                if row["type"] == "run_started":
                    config = dict(row["payload"].get("config") or {})
                    mode = row["payload"].get("mode")
            known = {k: v for k, v in config.items() if k in type(self.settings).model_fields}
            rt = self.create_chat(chat_id, overrides=known, mode=mode, announce=False, **chat_kwargs)
            labels = {r.id: r.label for r in rt.state.requests.values()}
            rt.toolbox.rebuild(self.store.rows(chat_id), labels)  # the toolbox is a projection of the log
            rt.supervisor.recover()
            out.append(rt)
        return out

    def chat(self, chat_id: str) -> ChatRuntime:
        return self.chats[chat_id]

    # ---- conveniences over a chat ----

    def post_message(
        self, chat_id: str, sender: str, text: str, reply_to: int | None = None, broadcast: bool = False
    ) -> Message:
        return self.chats[chat_id].post_message(sender, text, reply_to, broadcast)

    def kill_agent(self, chat_id: str, agent_id: str) -> bool:
        return self.chats[chat_id].kill_agent(agent_id)

    def subscribe(self, callback: Callable[[Any], None], chat_id: str | None = None) -> Callable[[], None]:
        """Synchronous callback per committed event (e.g. queue.put_nowait). Returns unsubscribe."""
        return self.store.subscribe(callback, chat_id)

    def subscribe_frames(self, callback: Callable[[dict[str, Any]], None], chat_id: str) -> Callable[[], None]:
        """Transient frames for a chat's live viewers (e.g. typing). Never stored, no eid."""
        entry = (chat_id, callback)
        self._frame_subs.append(entry)

        def unsubscribe() -> None:
            if entry in self._frame_subs:
                self._frame_subs.remove(entry)

        return unsubscribe

    def broadcast(self, chat_id: str, frame: dict[str, Any]) -> None:
        for cid, callback in list(self._frame_subs):
            if cid == chat_id:
                callback(frame)

    async def close_chat(self, chat_id: str) -> bool:
        """Stop a chat for good: its co-worker sim, router, watchdog and agents are cancelled and
        the chat is forgotten, so nothing more is posted or billed. Its events stay in the database."""
        rt = self.chats.pop(chat_id, None)
        if rt is None:
            return False
        await rt.stop()
        return True

    def events(self, chat_id: str | None = None, since: int = 0) -> list[dict[str, Any]]:
        """Persisted events in wire format, eid > since."""
        return self.store.rows(chat_id, since)

    def is_quiescent(self) -> bool:
        return all(rt.is_quiescent() for rt in self.chats.values())

    async def shutdown(self, close_db: bool = True) -> None:
        for rt in list(self.chats.values()):
            await rt.stop()
        if close_db:
            self.store.close()
