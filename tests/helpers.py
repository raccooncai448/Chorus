"""Shared test helpers: a hand-built trace builder and small scenario factories."""
from __future__ import annotations

from typing import Any

from chorus import events as ev
from chorus.ingest import mentions_assistant
from chorus.scenarios import Scenario, parse_scenario
from chorus.state import AgentInfo, ChatState, Message, Request, Turn, apply


class Trace:
    """Builds a trace by hand, event by event, through the real reducer. Nothing stops a
    test from appending an event the engine would never emit: that is the point."""

    def __init__(self, chat_id: str = "c", config: dict[str, Any] | None = None, start: bool = True) -> None:
        self.chat_id = chat_id
        self.state = ChatState(chat_id=chat_id)
        self.events: list[Any] = []
        self.eid = 0
        self.t = 0.0
        if start:
            self.add("run_started", "system", mode="sim", config=config or {})

    def add(self, type: str, actor: str, **payload: Any) -> Any:
        e = ev.make(type, actor, self.chat_id, **payload)
        self.eid += 1
        e.eid, e.t, e.ts = self.eid, self.t, "ts"
        apply(self.state, e)
        self.events.append(e)
        return e

    def at(self, t: float) -> Trace:
        self.t = t
        return self

    # ---- well-formed building blocks ----

    def msg(self, sender: str, text: str, reply_to: int | None = None) -> Message:
        m = Message(
            chat_id=self.chat_id, seq=self.state.next_seq, sender=sender, text=text, reply_to=reply_to,
            mentions_agent=mentions_assistant(text),
        )
        self.add("message_logged", "ingest", message=m)
        return m

    def classified(self, seq: int, kind: str, target: str | None = None, method: str = "oracle") -> None:
        self.add("message_classified", "router", seq=seq, kind=kind, target=target, method=method)

    def create(self, m: Message, depends_on: str | None = None, classify: bool = True) -> Request:
        if classify:
            self.classified(m.seq, "FOLLOW_UP" if depends_on else "NEW", depends_on)
        rid = f"{self.chat_id}:{m.seq}"
        parent = self.state.requests[depends_on] if depends_on else None
        r = Request(
            id=rid, label=f"R{len(self.state.requests) + 1}", chat_id=self.chat_id,
            thread_id=parent.thread_id if parent else rid, depends_on=depends_on, origin_seq=m.seq,
            requester=m.sender, turns=[Turn(seq=m.seq, sender=m.sender, text=m.text, kind="create")], version=m.seq,
        )
        self.add("request_created", "router", request=r)
        return self.state.requests[rid]

    def new(self, sender: str = "Alice", text: str = "@agent do it") -> Request:
        return self.create(self.msg(sender, text))

    def amend(self, rid: str, sender: str = "Alice", text: str = "change it") -> Message:
        m = self.msg(sender, text)
        self.classified(m.seq, "AMEND", rid)
        row = self.state.requests[rid].model_copy(deep=True)
        row.turns.append(Turn(seq=m.seq, sender=sender, text=text, kind="amend"))
        row.version = m.seq
        self.add("request_amended", "router", request=row, by=sender, seq=m.seq, cause="message")
        return m

    def cancel(self, rid: str, sender: str = "Alice", ack: bool = True) -> Message:
        m = self.msg(sender, "never mind")
        self.classified(m.seq, "CANCEL", rid)
        self.add("request_cancelled", "router", request=self.row(rid), by=sender, seq=m.seq)
        if ack:
            self.reply(rid, kind="cancel_ack", text="Cancelled.", reply_to=m.seq, gate=False)
        return m

    def fail(self, rid: str, reason: str = "boom", reply: bool = True) -> None:
        self.add("request_failed", "supervisor", request=self.row(rid), reason=reason)
        if reply:
            r = self.state.requests[rid]
            self.reply(rid, kind="failure", text=f"I couldn't complete this: {reason}.", reply_to=r.origin_seq, gate=False)

    def spawn(self, thread_id: str, agent_id: str | None = None, phase: str = "queued") -> AgentInfo:
        a = AgentInfo(
            id=agent_id or f"A{len(self.state.agents) + 1}", chat_id=self.chat_id, thread_id=thread_id, phase=phase,  # type: ignore[arg-type]
        )
        self.add("agent_spawned", "supervisor", agent=a, seeded=False)
        return a

    def phase(self, agent_id: str, phase: str) -> None:
        a = self.state.agents[agent_id].model_copy(deep=True, update={"phase": phase})
        self.add("agent_phase", f"agent:{agent_id}", agent=a)

    def start(self, rid: str, agent_id: str = "A1") -> None:
        self.add("request_started", f"agent:{agent_id}", request=self.row(rid), agent_id=agent_id)

    def row(self, rid: str) -> Request:
        return self.state.requests[rid].model_copy(deep=True)

    def canonical(self, rid: str, stamp: int) -> str:
        r = self.state.requests[rid]
        return f"{r.label}@{stamp}: " + "|".join(t.text for t in r.turns if t.seq <= stamp)

    def reply(
        self,
        rid: str,
        *,
        kind: str | None = None,
        stamp: int | None = None,
        text: str | None = None,
        reply_to: int | None = -1,
        gate: bool = True,
        barrier: int | None = None,
        agent_id: str = "A1",
    ) -> Message:
        """Post a reply. With defaults it is exactly what the sequencer would post."""
        r = self.state.requests[rid]
        if kind is None:
            kind = "answer" if r.emitted is None else "correction"
        if kind in ("answer", "correction") and stamp is None:
            stamp = r.version
        if reply_to == -1:
            reply_to = r.origin_seq if kind == "answer" else r.last_reply_seq
        if text is None:
            text = self.canonical(rid, stamp) if stamp is not None else ""
        if gate and stamp is not None:
            self.add(
                "answer_submitted", "sequencer", agent_id=agent_id, request_id=rid, stamp=stamp,
                barrier=self.state.last_inbound_seq if barrier is None else barrier,
            )
            self.add("gate_verdict", "sequencer", request_id=rid, stamp=stamp, version=r.version, verdict="ok")
        m = Message(
            chat_id=self.chat_id, seq=self.state.next_seq, sender="agent", is_agent=True, text=text,
            reply_to=reply_to, request_id=rid, version=stamp, reply_kind=kind,  # type: ignore[arg-type]
        )
        self.add("reply_posted", "sequencer", message=m, request=self.row(rid), kind=kind)
        return m

    def finish(self, reason: str = "quiescent") -> list[Any]:
        self.add("run_finished", "system", reason=reason)
        return self.events


def one_request_scenario(
    amend_at: float | None = None,
    router_latency: float = 0.0,
    steps: list[float] | None = None,
    refold: list[float] | None = None,
    overrides: dict[str, Any] | None = None,
    kills: list[dict[str, Any]] | None = None,
    name: str = "one_request",
) -> Scenario:
    """One request at t=0 and, optionally, one amendment to it."""
    messages: list[dict[str, Any]] = [
        {"id": "m1", "at": 0.0, "from": "Alice", "text": "@agent BTC funding this week", "expect": {"kind": "NEW"}}
    ]
    latency = {}
    if amend_at is not None:
        messages.append(
            {"id": "m2", "at": amend_at, "from": "Alice", "text": "make it 30 days", "expect": {"kind": "AMEND", "target": "m1"}}
        )
        latency["m2"] = router_latency
    return parse_scenario(
        {
            "name": name,
            "people": ["Alice"],
            "overrides": overrides or {},
            "messages": messages,
            "kills": kills or [],
            "mock": {
                "router_latency_by_message": latency,
                "work": {"m1": {"steps": steps or [5.0], "refold_steps": refold or [1.0]}},
            },
        }
    )


def strip(events: list[Any]) -> list[dict[str, Any]]:
    """A trace as plain dicts with the wall-clock ts removed."""
    return [e.model_dump(exclude={"ts"}) for e in events]


def with_engine(body: Any, overrides: dict[str, Any] | None = None, **engine_kwargs: Any) -> Any:
    """Run `await body(engine)` on a fresh virtual-time loop with an in-memory engine."""
    from chorus.clock import run_virtual
    from chorus.config import sim_settings
    from chorus.engine import Engine

    async def main() -> Any:
        engine = Engine(sim_settings(overrides), mode="sim", db_path=":memory:", **engine_kwargs)
        try:
            return await body(engine)
        finally:
            await engine.shutdown()

    return run_virtual(main())
