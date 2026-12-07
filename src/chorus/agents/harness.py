"""Agent harness: deterministic code that drives a brain (spec 5.3).

The loop, wake-ups, stamps and the gate protocol are identical in every mode, so the
simulator tests the real control flow. The wake-up is only a signal; the board is the truth.
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any

from chorus import events as ev
from chorus.agents.brain import (
    Abandon,
    Brain,
    Conversation,
    Submit,
    ToolCall,
    ToolCalls,
    ToolResult,
    call_runner,
    ended_note,
    render_turn,
)
from chorus.agents.tools import DELEGATE_TOOL, ToolContext
from chorus.state import AgentInfo, Request
from chorus.store import atomic

if TYPE_CHECKING:  # pragma: no cover
    from chorus.engine import ChatRuntime


class Agent:
    def __init__(self, rt: ChatRuntime, agent_id: str, thread_id: str, convo: Conversation) -> None:
        self.rt = rt
        self.store = rt.store
        self.id = agent_id
        self.thread_id = thread_id
        self.actor = f"agent:{agent_id}"
        self.convo = convo
        self.brain: Brain | None = None
        self.wake = asyncio.Event()
        self.task: asyncio.Task[Any] | None = None
        self.steps = 0
        self.exited = False
        self.exit_error: str | None = None

    # ---- views ----

    @property
    def info(self) -> AgentInfo:
        return self.rt.state.agents[self.id]

    @property
    def applied(self) -> dict[str, int]:
        return self.convo.applied

    @property
    def input_tokens(self) -> int:
        return self.convo.input_tokens

    def next_request(self) -> Request | None:
        """First active unsettled request in my thread, creation order."""
        todo = self.rt.board.unsettled(self.thread_id)
        return todo[0] if todo else None

    def earlier_unsettled(self, req: Request) -> bool:
        return any(r.origin_seq < req.origin_seq for r in self.rt.board.unsettled(self.thread_id))

    # ---- emitting ----

    def _row(self, **update: Any) -> AgentInfo:
        base = {
            "applied": dict(self.convo.applied),
            "steps": self.steps,
            "input_tokens": self.convo.input_tokens,
        }
        base.update(update)
        return self.info.model_copy(deep=True, update=base)

    def set_phase(self, phase: str, request_id: str | None = None, tool: str | None = None) -> None:
        row = self._row(phase=phase, current_request=request_id, current_tool=tool)
        if row != self.info:
            self.store.emit(ev.make("agent_phase", self.actor, self.rt.chat_id, agent=row))

    def fold(self, req: Request) -> None:
        """Fold in the turns of `req` this agent has not seen. Synchronous."""
        r = self.rt.board.get(req.id)
        seen = self.applied.get(r.id, 0)
        new_turns = [t for t in r.turns if t.seq > seen]
        for t in new_turns:
            self.convo.queue_text(render_turn(r, t))
        self.applied[r.id] = r.version
        self.convo.stamp = r.version
        if new_turns:
            self.convo.fold_count[r.id] = self.convo.fold_count.get(r.id, 0) + 1
            self.store.emit(
                ev.make(
                    "agent_folded", self.actor, self.rt.chat_id,
                    agent=self._row(), request_id=r.id, from_version=seen, to_version=r.version,
                )
            )

    def note_ended_requests(self) -> None:
        """Queue '[R1 was cancelled]' or '[R1 failed]' once per ended request in my thread."""
        for r in self.rt.board.thread_requests(self.thread_id):
            if r.status != "active" and r.id not in self.convo.noted_ended:
                self.convo.noted_ended.append(r.id)
                self.convo.queue_text(ended_note(r))

    # ---- the loop ----

    async def agent_loop(self) -> None:
        rt = self.rt
        try:
            while True:
                self.wake.clear()  # clear, then read the board, then wait. Never reorder.
                req = self.next_request()
                if req is None:
                    rt.slots.release(self.thread_id)  # no-op if not held
                    self.set_phase("idle")
                    try:
                        await asyncio.wait_for(self.wake.wait(), rt.settings.KEEP_ALIVE_S)
                    except TimeoutError:
                        if self.try_retire("idle"):
                            return
                    continue
                self.set_phase("queued", req.id)
                await rt.slots.acquire(self.thread_id)  # idempotent for a holder
                await self.work_on(req)
                if self.input_tokens > rt.settings.AGENT_CONTEXT_TOKEN_LIMIT and self.try_retire("context"):
                    return
        except asyncio.CancelledError:
            self.exit_error = self.exit_error or "killed"
            raise
        except Exception as e:
            self.exit_error = repr(e)
            raise
        finally:
            rt.supervisor.on_agent_exit(self)  # @atomic; runs on return, exception and cancellation

    @atomic
    def try_retire(self, reason: str) -> bool:
        if self.next_request() is not None or self.wake.is_set():
            return False
        row = self._row(current_request=None, current_tool=None)
        self.store.emit(ev.make("agent_retired", self.actor, self.rt.chat_id, agent=row, reason=reason))
        return True

    async def work_on(self, req: Request) -> None:
        rt = self.rt
        board = rt.board
        convo = self.convo
        settings = rt.settings
        assert self.brain is not None
        r = board.get(req.id)
        if r.status != "active" or r.settled:
            return  # it ended while this agent waited for a slot
        convo.current_label = r.label
        convo.current_request_id = r.id
        convo.was_answered[r.id] = r.emitted is not None
        self.store.emit(
            ev.make("request_started", self.actor, rt.chat_id, request=r.model_copy(deep=True), agent_id=self.id)
        )
        self.fold(req)
        steps_since_fold = 0
        total = 0
        while True:
            if steps_since_fold >= settings.MAX_STEPS or total >= 4 * settings.MAX_STEPS:
                rt.supervisor.fail(req.id, "step limit reached")
                return
            self.set_phase("thinking", req.id)
            async with rt.llm_permits:
                action = await self.brain.next_action(convo)
            steps_since_fold += 1
            total += 1
            self.steps += 1

            # ---- step boundary: synchronous until the next await ----
            self.note_ended_requests()
            r = board.get(req.id)
            if r.status != "active":
                convo.close_open_tools("Interrupted: this request ended.")
                return
            if self.earlier_unsettled(req):  # an earlier request in my thread now needs work
                convo.close_open_tools("Interrupted: an earlier request changed. Handle it first.")
                return
            if r.version > self.applied[req.id]:
                if isinstance(action, Submit):  # the draft is already stale: do not submit it
                    convo.close_open_tools("Not posted: the request changed.")
                    self.fold(req)
                    steps_since_fold = 0
                    continue
                self.fold(req)  # tool calls still run; the update text follows their results
                steps_since_fold = 0

            if isinstance(action, ToolCalls):
                self.set_phase("tool", req.id, action.calls[0].name if action.calls else None)
                subs: list[int | None] = []  # a delegate call's 1-based index among the step's delegates
                for c in action.calls:
                    is_delegate = c.name.strip().lower() == DELEGATE_TOOL
                    subs.append(sum(1 for s in subs if s is not None) + 1 if is_delegate else None)
                t_tools = rt.now()
                results = await self.run_tools_preemptible(req, action.calls, subs)
                if results is None:
                    ran = f"Stopped after running for {rt.now() - t_tools:.1f} s"
                    # Preempted: the request was amended or ended (or an earlier one in the thread
                    # changed) while the tools ran. They were stopped; act on the change now.
                    self.note_ended_requests()
                    r = board.get(req.id)
                    if r.status != "active":
                        convo.close_open_tools(f"{ran}: this request ended.")
                        return
                    if self.earlier_unsettled(req):
                        convo.close_open_tools(f"{ran}: an earlier request changed. Handle it first.")
                        return
                    convo.close_open_tools(f"{ran}, before finishing: the request changed. Read the update and act on it.")
                    self.fold(req)
                    steps_since_fold = 0
                    continue
                for c, res in zip(action.calls, results):
                    convo.add_tool_result(c.id, res.text, res.is_error)
            elif isinstance(action, Submit) and action.request_label != req.label:
                convo.add_tool_result(
                    action.tool_use_id, "You are working on " + req.label + ". Submit that request.", True
                )
            elif isinstance(action, Submit):
                stamp = self.applied[req.id]
                self.set_phase("submitting", req.id)
                self.store.emit(
                    ev.make("answer_drafted", self.actor, rt.chat_id, agent_id=self.id, request_id=req.id, stamp=stamp)
                )
                if settings.SUBMIT_DELAY_S:
                    await asyncio.sleep(settings.SUBMIT_DELAY_S)
                v = await rt.sequencer.submit(self.id, req.id, stamp, action.text)
                if v.kind in ("ok", "duplicate"):
                    convo.add_tool_result(action.tool_use_id, "Posted.")
                    return
                if v.kind == "dropped":
                    convo.add_tool_result(action.tool_use_id, "Not posted: the request ended.", True)
                    return
                if v.kind == "dep_unsettled":
                    convo.add_tool_result(
                        action.tool_use_id, "Not posted yet: an earlier request must be settled first.", True
                    )
                    return
                if v.kind == "stale":
                    convo.add_tool_result(
                        action.tool_use_id, "Not posted: the request changed. Revise and submit again.", True
                    )
                    self.fold(req)
                    steps_since_fold = 0
            elif isinstance(action, Abandon):
                convo.close_open_tools("Abandoned.")
                rt.supervisor.fail(req.id, action.reason)
                return

    def tool_context(self, req: Request, sub: int | None = None) -> ToolContext:
        """What a tool may see: this chat's state and toolbox, the request, and what delegate needs."""
        rt = self.rt

        def emit(event_type: str, **payload: Any) -> None:
            self.store.emit(
                ev.make(event_type, self.actor, rt.chat_id, agent_id=self.id, request_id=req.id, **payload)
            )

        return ToolContext(
            state=rt.state, chat_id=rt.chat_id, request_id=req.id, request_label=req.label, agent_id=self.id,
            toolbox=rt.toolbox, client=getattr(self.brain, "client", None), model=rt.settings.AGENT_MODEL,
            llm_permits=rt.llm_permits, emit=emit, now=rt.now, runner=rt.tool_runner, sub=sub,
        )

    def _must_preempt(self, req: Request) -> bool:
        r = self.rt.board.get(req.id)
        return r.status != "active" or r.version > self.applied[req.id] or self.earlier_unsettled(req)

    async def run_tools_preemptible(
        self, req: Request, calls: list[ToolCall], subs: list[int | None]
    ) -> list[ToolResult] | None:
        """Run a step's tool calls together. If the request is amended or ends while they run, stop
        them (a sandboxed tool's process is killed) and return None. With PREEMPT_TOOLS off, or when
        nothing changes, this is a plain gather."""
        work: asyncio.Future[list[ToolResult]] = asyncio.gather(*(self.run_tool(req, c, s) for c, s in zip(calls, subs)))
        if not self.rt.settings.PREEMPT_TOOLS:
            return list(await work)
        try:
            while True:
                if self._must_preempt(req):
                    break
                self.wake.clear()  # the outer loop re-reads the board, so nothing is lost by clearing
                if self._must_preempt(req):
                    break
                waker: asyncio.Future[Any] = asyncio.ensure_future(self.wake.wait())
                try:
                    await asyncio.wait({work, waker}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    waker.cancel()
                if work.done():
                    return list(work.result())
        except asyncio.CancelledError:
            work.cancel()
            raise
        if work.done() and not work.cancelled() and work.exception() is None:
            return list(work.result())  # finished in the same instant: keep the results
        self._preempting = True
        try:
            work.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await work
        finally:
            self._preempting = False
        self.wake.set()  # leave the wake for the outer loop
        return None

    async def run_tool(self, req: Request, call: ToolCall, sub: int | None = None) -> ToolResult:
        """Dispatch `noop` here; everything else goes to the injected tool runner."""
        rt = self.rt
        self.store.emit(
            ev.make(
                "tool_started", self.actor, rt.chat_id,
                agent_id=self.id, request_id=req.id, tool=call.name, args=dict(call.args),
            )
        )
        t0 = rt.now()
        try:
            if call.name == "noop":
                await asyncio.sleep(float(call.args.get("seconds", 0.0)))  # not scaled by TOOL_LATENCY_SCALE
                res = ToolResult("")
            elif rt.tool_runner is None:
                res = ToolResult(f"Unknown tool: {call.name}", True)
            else:
                try:
                    res = await call_runner(rt.tool_runner, call.name, call.args, rt.settings, self.tool_context(req, sub))
                except Exception as e:  # noqa: BLE001 - a tool failure is a result the model can relay, not a crash
                    res = ToolResult(f"Tool error: {e!r}", True)
        except asyncio.CancelledError:
            if not getattr(self, "_preempting", False):
                raise  # killed: the supervisor accounts for it
            # Preempted mid-run: the call still gets its closing event.
            self.store.emit(
                ev.make(
                    "tool_finished", self.actor, rt.chat_id,
                    agent_id=self.id, request_id=req.id, tool=call.name,
                    ms=round((rt.now() - t0) * 1000.0, 3), ok=False,
                )
            )
            raise
        self.store.emit(
            ev.make(
                "tool_finished", self.actor, rt.chat_id,
                agent_id=self.id, request_id=req.id, tool=call.name,
                ms=round((rt.now() - t0) * 1000.0, 3), ok=not res.is_error,
            )
        )
        return res
