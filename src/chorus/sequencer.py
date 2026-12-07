"""Sequencer: the only component that posts replies (spec 5.4)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from chorus import events as ev
from chorus.state import Message, Request
from chorus.store import atomic

if TYPE_CHECKING:  # pragma: no cover
    from chorus.engine import ChatRuntime

ACTOR = "sequencer"


@dataclass
class Verdict:
    kind: str  # ok | stale | duplicate | dep_unsettled | dropped
    dep: str | None = None
    reply_seq: int | None = None


class Sequencer:
    def __init__(self, rt: ChatRuntime) -> None:
        self.rt = rt
        self.store = rt.store

    async def submit(self, agent_id: str, request_id: str, stamp: int, text: str) -> Verdict:
        rt = self.rt
        state = rt.state
        barrier = state.last_inbound_seq  # snapshot, read synchronously on entry
        self.store.emit(
            ev.make(
                "answer_submitted", ACTOR, rt.chat_id,
                agent_id=agent_id, request_id=request_id, stamp=stamp, barrier=barrier,
            )
        )
        while state.routed_seq < barrier:  # wait for the router to catch up to the barrier
            rt.caught_up.clear()
            await rt.caught_up.wait()
        return self._gate_and_post(request_id, stamp, text)

    def _verdict(self, r: Request, stamp: int, kind: str, dep: str | None = None) -> Verdict:
        self.store.emit(
            ev.make(
                "gate_verdict", ACTOR, self.rt.chat_id,
                request_id=r.id, stamp=stamp, version=r.version, verdict=kind, dep=dep,
            )
        )
        return Verdict(kind, dep=dep)

    @atomic
    def _gate_and_post(self, request_id: str, stamp: int, text: str) -> Verdict:
        state = self.rt.state
        r = state.requests[request_id]
        if r.status != "active":
            return self._verdict(r, stamp, "dropped")
        if stamp != r.version:
            return self._verdict(r, stamp, "stale")
        d = state.requests.get(r.depends_on) if r.depends_on else None
        if d is not None and not d.settled:
            return self._verdict(r, stamp, "dep_unsettled", dep=d.id)
        if r.emitted == stamp:
            return self._verdict(r, stamp, "duplicate")
        kind = "answer" if r.emitted is None else "correction"
        reply_to = r.origin_seq if kind == "answer" else r.last_reply_seq
        self._verdict(r, stamp, "ok")
        msg = self._post(r, kind, text, reply_to, stamp)
        return Verdict("ok", reply_seq=msg.seq)

    def _post(self, r: Request, kind: str, text: str, reply_to: int | None, version: int | None) -> Message:
        msg = Message(
            chat_id=self.rt.chat_id,
            seq=self.rt.state.next_seq,
            sender="agent",
            is_agent=True,
            text=text,
            reply_to=reply_to,
            request_id=r.id,
            version=version,
            reply_kind=kind,  # type: ignore[arg-type]
        )
        # The reducer sets emitted, last_reply_seq, phase and settled on the row.
        self.store.emit(
            ev.make("reply_posted", ACTOR, self.rt.chat_id, message=msg, request=r.model_copy(deep=True), kind=kind)
        )
        return msg

    # Synchronous helpers, called from inside other atomic blocks.

    def post_cancel_ack(self, request_id: str, reply_to: int) -> Message:
        return self._post(self.rt.state.requests[request_id], "cancel_ack", "Cancelled.", reply_to, None)

    def post_failure(self, request_id: str, reason: str) -> Message:
        r = self.rt.state.requests[request_id]
        return self._post(r, "failure", f"I couldn't complete this: {reason}.", r.origin_seq, None)
