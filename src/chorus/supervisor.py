"""Supervisor: spawning, crashes, deadlines, router-worker restarts, process recovery (spec 5.5)."""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from chorus import events as ev
from chorus.agents.brain import Conversation
from chorus.agents.harness import Agent
from chorus.state import AgentInfo
from chorus.store import atomic

if TYPE_CHECKING:  # pragma: no cover
    from chorus.engine import ChatRuntime

log = logging.getLogger("chorus.supervisor")
ACTOR = "supervisor"
WATCHDOG_PERIOD_S = 1.0


class Supervisor:
    def __init__(self, rt: ChatRuntime) -> None:
        self.rt = rt
        self.store = rt.store

    # ---- agents ----

    def spawn(self, thread_id: str, seeded: bool) -> Agent | None:
        """Sync; idempotent per thread; callable inside atomic blocks."""
        rt = self.rt
        if rt.closed or rt.board.live_agent(thread_id) is not None:
            return None
        agent_id = f"A{len(rt.state.agents) + 1}"
        convo = Conversation.seeded(rt.state, thread_id) if seeded else Conversation()
        agent = Agent(rt, agent_id, thread_id, convo)
        info = AgentInfo(id=agent_id, chat_id=rt.chat_id, thread_id=thread_id, applied=dict(convo.applied))
        self.store.emit(ev.make("agent_spawned", ACTOR, rt.chat_id, agent=info, seeded=seeded))
        rt.agents[agent_id] = agent
        agent.brain = rt.brain_factory(rt, agent)
        agent.task = asyncio.get_running_loop().create_task(agent.agent_loop(), name=f"{rt.chat_id}/{agent_id}")
        # Safety net: a task cancelled before its first step never runs its finally block.
        agent.task.add_done_callback(lambda task, a=agent: self._agent_task_done(a, task))  # type: ignore[misc]
        return agent

    def _agent_task_done(self, agent: Agent, task: asyncio.Task[Any]) -> None:
        if not task.cancelled():
            exc = task.exception()  # mark as retrieved
            if exc is not None and agent.exit_error is None:
                agent.exit_error = repr(exc)
        elif agent.exit_error is None:
            agent.exit_error = "killed"
        self.on_agent_exit(agent)

    @atomic
    def on_agent_exit(self, agent: Agent) -> None:
        """From agent_loop's finally: runs on return, exception and cancellation. Idempotent."""
        rt = self.rt
        if agent.exited:
            return
        agent.exited = True
        rt.agents.pop(agent.id, None)
        if rt.closed:
            return
        rt.slots.release(agent.thread_id)
        rt.slots.forget_waiter(agent.thread_id)
        info = agent.info
        if info.live:  # not retired: an exception, or cancelled by kill_agent
            error = agent.exit_error or "exited unexpectedly"
            self.store.emit(
                ev.make("agent_crashed", ACTOR, rt.chat_id, agent=info.model_copy(deep=True), error=error)
            )
            self._restart_requests(agent.thread_id, agent.id)
        if rt.board.unsettled(agent.thread_id):  # also the safety net after a retire
            self.spawn(agent.thread_id, seeded=True)

    def _restart_requests(self, thread_id: str, agent_id: str) -> None:
        rt = self.rt
        for r in rt.board.unsettled(thread_id):
            if r.restarts >= rt.settings.AGENT_RESTARTS:
                self.fail(r.id, "the worker crashed repeatedly")
            else:
                row = r.model_copy(deep=True, update={"restarts": r.restarts + 1})
                self.store.emit(ev.make("request_restarted", ACTOR, rt.chat_id, request=row, agent_id=agent_id))

    @atomic
    def fail(self, request_id: str, reason: str) -> None:
        rt = self.rt
        r = rt.board.get(request_id)
        if r.status != "active":
            return
        self.store.emit(ev.make("request_failed", ACTOR, rt.chat_id, request=r.model_copy(deep=True), reason=reason))
        rt.sequencer.post_failure(r.id, reason)
        self.wake_if_live(r.thread_id, r.id)

    def wake_if_live(self, thread_id: str, request_id: str, actor: str = ACTOR) -> bool:
        rt = self.rt
        a = rt.board.live_agent(thread_id)
        if a is None:
            return False
        self.store.emit(ev.make("agent_woken", actor, rt.chat_id, agent_id=a.id, request_id=request_id))
        obj = rt.agents.get(a.id)
        if obj is not None:
            obj.wake.set()
        return True

    def kill(self, agent_id: str) -> bool:
        """Used by scenarios and tests: cancel the agent's task; on_agent_exit does the rest."""
        agent = self.rt.agents.get(agent_id)
        if agent is None or agent.task is None or agent.task.done():
            return False
        agent.exit_error = "killed"
        agent.task.cancel()
        return True

    # ---- deadlines ----

    async def watchdog(self) -> None:
        while True:
            await asyncio.sleep(WATCHDOG_PERIOD_S)
            self.check_deadlines()

    @atomic
    def check_deadlines(self) -> None:
        rt = self.rt
        now = rt.now()
        for r in list(rt.state.requests.values()):
            if r.status != "active" or r.settled or r.started_t is None:
                continue  # never started: queued for a slot, or behind an earlier request
            if not rt.slots.holds(r.thread_id):
                continue  # started once, but its thread is waiting for a work slot again
            if now - r.updated_t >= rt.settings.REQUEST_DEADLINE_S:
                self.fail(r.id, "timed out")

    # ---- the router worker ----

    def start_router(self) -> None:
        rt = self.rt
        rt.router_task = asyncio.get_running_loop().create_task(rt.router.worker(), name=f"{rt.chat_id}/router")
        rt.router_task.add_done_callback(self._router_done)

    def _router_done(self, task: asyncio.Task[Any]) -> None:
        """The worker must never stop: restart it and re-enqueue inbound seqs above routed_seq."""
        rt = self.rt
        if not task.cancelled() and task.exception() is not None:
            log.error("router worker for %s exited: %r", rt.chat_id, task.exception())
        if rt.closed:
            return
        self.requeue_unrouted()
        self.start_router()

    def requeue_unrouted(self) -> None:
        rt = self.rt
        rt.router_queue = asyncio.Queue()
        for seq in sorted(rt.state.messages):
            if seq > rt.state.routed_seq and not rt.state.messages[seq].is_agent:
                rt.router_queue.put_nowait(seq)

    # ---- process restart ----

    @atomic
    def recover(self) -> None:
        """After folding all events (chorus serve --recover): every agent the log lists as live
        is gone, so record that, re-enqueue unrouted messages, and reseed threads with work."""
        rt = self.rt
        for a in list(rt.state.agents.values()):
            if a.live:
                self.store.emit(
                    ev.make("agent_crashed", ACTOR, rt.chat_id, agent=a.model_copy(deep=True), error="process restart")
                )
                self._restart_requests(a.thread_id, a.id)
        self.requeue_unrouted()
        for thread_id in list(rt.state.threads):
            if rt.board.unsettled(thread_id):
                self.spawn(thread_id, seeded=True)
