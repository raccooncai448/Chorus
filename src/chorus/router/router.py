"""Router: one worker per chat, messages in seq order, one at a time (spec 5.2)."""
from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from chorus import events as ev
from chorus.router import rules
from chorus.router.classifier import (
    Decision,
    Kind,
    default_decision,
    resolve_reply_to,
    validate,
    with_reply_target,
)
from chorus.state import Message, Request, Turn
from chorus.store import atomic

if TYPE_CHECKING:  # pragma: no cover
    from chorus.engine import ChatRuntime

log = logging.getLogger("chorus.router")
ACTOR = "router"
RECENT_N = 6
CANDIDATE_CAP = 24


def with_turn(r: Request, msg: Message, kind: str) -> Request:
    """The request with a new Turn and version = msg.seq (a fresh row)."""
    text = msg.text if kind != "dep_changed" else f"The request this depends on changed: {msg.text}"
    row = r.model_copy(deep=True)
    row.turns.append(Turn(seq=msg.seq, sender=msg.sender, text=text, kind=kind))  # type: ignore[arg-type]
    row.version = msg.seq
    return row


class Router:
    def __init__(self, rt: ChatRuntime) -> None:
        self.rt = rt
        self.store = rt.store
        #: (seq, rule decision or None) per message, when rt.shadow_rules is on and rules are off.
        self.rule_shadow: list[tuple[int, Decision | None]] = []
        #: seq -> a classification started ahead of the message's turn (live chats, ROUTER_PREFETCH).
        self._ahead: dict[int, asyncio.Task[tuple[tuple[Any, ...], Decision]]] = {}

    # ---- classifying ahead ----
    # Messages are still applied strictly one at a time, in seq order. Only the model call is
    # started early, against the board as it was then; when the message's turn comes the early
    # answer is used only if it cannot have been changed by what was applied in between.

    def _board_sig(self) -> tuple[Any, ...]:
        return tuple((r.id, r.version, r.status, r.settled) for r in self.rt.state.requests.values())

    async def _classify_ahead(self, msg: Message) -> tuple[tuple[Any, ...], Decision]:
        sig = self._board_sig()
        d = await asyncio.wait_for(
            self.rt.classifier.classify(self.hinted(msg), self.candidates(msg), self.recent(msg.seq)),
            self.rt.settings.ROUTER_TIMEOUT_S,
        )
        return sig, d

    def _prefetch(self, after_seq: int) -> None:
        rt = self.rt
        n = rt.settings.ROUTER_PREFETCH
        if n <= 0 or not rt.rules_enabled:
            return
        self._ahead = {s: t for s, t in self._ahead.items() if s >= after_seq}  # keep this message's own
        waiting = sorted(s for s, m in rt.state.messages.items() if s > after_seq and not m.is_agent)
        for s in waiting[:n]:
            if s not in self._ahead:
                task = asyncio.get_running_loop().create_task(self._classify_ahead(rt.state.messages[s]))
                task.add_done_callback(lambda t: t.cancelled() or t.exception())  # never "never retrieved"
                self._ahead[s] = task

    async def _early(self, msg: Message) -> Decision | None:
        task = self._ahead.pop(msg.seq, None)
        if task is None:
            return None
        try:
            sig, d = await task
        except Exception:  # noqa: BLE001 - classify it again in turn
            return None
        if sig == self._board_sig():
            return d  # nothing was applied in between: exactly what a fresh call would have seen
        # The board moved. A confident "new, self-contained request" for an addressed, top-level
        # message does not depend on the board; anything else is classified again.
        if d.kind == Kind.NEW and d.confidence >= 0.85 and msg.mentions_agent and msg.reply_to is None:
            return d
        return None

    def candidates(self, msg: Message | None = None) -> list[Request]:
        rt = self.rt
        cands = rt.board.candidates(rt.now(), rt.settings.CANDIDATE_WINDOW_S, CANDIDATE_CAP)
        if msg is not None:
            cands = with_reply_target(cands, resolve_reply_to(rt.state, msg.reply_to))
        return cands

    def hinted(self, msg: Message) -> Message:
        """For the classifier only: point reply_to straight at the request the reply chain
        resolves to, so its reply-to hint names that request wherever in the chain the reply sits."""
        t = resolve_reply_to(self.rt.state, msg.reply_to)
        if t is None or msg.reply_to == t.origin_seq:
            return msg
        return msg.model_copy(update={"reply_to": t.origin_seq})

    def recent(self, before_seq: int, n: int = RECENT_N) -> list[Message]:
        msgs = self.rt.state.messages
        seqs = [s for s in sorted(msgs) if s < before_seq][-n:]
        return [msgs[s] for s in seqs]

    async def worker(self) -> None:
        rt = self.rt
        while True:
            seq = await rt.router_queue.get()
            msg = rt.state.messages[seq]
            if rt.state.routed_seq >= seq:
                continue
            t0 = rt.now()
            cands: list[Request] = []
            try:
                cands = self.candidates(msg)
                d: Decision | None = None
                if rt.rules_enabled:
                    d = rules.classify(msg, cands, rt.state, rt.settings, rt.now())
                elif rt.shadow_rules:
                    self.rule_shadow.append((seq, rules.classify(msg, cands, rt.state, rt.settings, rt.now())))
                self._prefetch(seq)
                if d is None:
                    d = await self._early(msg)
                if d is None:
                    d = await asyncio.wait_for(
                        rt.classifier.classify(self.hinted(msg), cands, self.recent(seq)),
                        rt.settings.ROUTER_TIMEOUT_S,
                    )
                    # The board may have moved while the classifier ran (a request failed or
                    # was answered); validate against the candidates as they are now.
                    cands = self.candidates(msg)
                d = validate(d, msg, cands, rt.state, rt.settings)
            except Exception as e:  # noqa: BLE001 - timeout, API error, bug: the worker must always reach apply
                if not isinstance(e, asyncio.TimeoutError):
                    log.warning("classifier failed for %s seq %s: %r", rt.chat_id, seq, e)
                d = default_decision(msg, self.candidates(msg), None, repr(e), rt.state)
            self.apply(msg, d, latency_ms=round((rt.now() - t0) * 1000.0, 3))

    @atomic
    def apply(self, msg: Message, d: Decision, latency_ms: float = 0.0) -> None:
        rt = self.rt
        state = rt.state
        emit = self.store.emit
        if state.routed_seq >= msg.seq:
            return  # already applied (restart safety)
        emit(
            ev.make(
                "message_classified", ACTOR, rt.chat_id,
                seq=msg.seq, kind=d.kind.value, target=d.target, confidence=d.confidence,
                method=d.method, reason=d.reason[:300], latency_ms=latency_ms,
            )
        )  # the reducer sets routed_seq = msg.seq
        if d.kind == Kind.NEW:
            r = self.make_request(msg, d, thread_id=None, depends_on=None)
            emit(ev.make("request_created", ACTOR, rt.chat_id, request=r))
            rt.supervisor.spawn(r.thread_id, seeded=False)
        elif d.kind == Kind.FOLLOW_UP:
            assert d.target is not None
            t = rt.board.get(d.target)
            r = self.make_request(msg, d, thread_id=t.thread_id, depends_on=t.id)
            emit(ev.make("request_created", ACTOR, rt.chat_id, request=r))
            self.wake_or_spawn(t.thread_id, r.id)
        elif d.kind == Kind.AMEND:
            assert d.target is not None
            t = rt.board.get(d.target)
            emit(
                ev.make(
                    "request_amended", ACTOR, rt.chat_id,
                    request=with_turn(t, msg, "amend"), by=msg.sender, seq=msg.seq, cause="message",
                )
            )
            for dep in rt.board.in_flight_dependents(t.id):
                emit(
                    ev.make(
                        "request_amended", ACTOR, rt.chat_id,
                        request=with_turn(dep, msg, "dep_changed"), by=msg.sender, seq=msg.seq, cause="dependency",
                    )
                )
            self.wake_or_spawn(t.thread_id, t.id)
        elif d.kind == Kind.CANCEL:
            assert d.target is not None
            t = rt.board.get(d.target)
            emit(
                ev.make(
                    "request_cancelled", ACTOR, rt.chat_id,
                    request=t.model_copy(deep=True), by=msg.sender, seq=msg.seq,
                )
            )
            rt.sequencer.post_cancel_ack(t.id, reply_to=msg.seq)
            rt.supervisor.wake_if_live(t.thread_id, t.id, actor=ACTOR)  # so the agent stops
        rt.caught_up.set()

    def make_request(self, msg: Message, d: Decision, thread_id: str | None, depends_on: str | None) -> Request:
        rt = self.rt
        rid = f"{rt.chat_id}:{msg.seq}"
        return Request(
            id=rid,
            label=f"R{len(rt.state.requests) + 1}",
            chat_id=rt.chat_id,
            thread_id=thread_id or rid,
            depends_on=depends_on,
            origin_seq=msg.seq,
            requester=msg.sender,
            turns=[Turn(seq=msg.seq, sender=msg.sender, text=msg.text, kind="create")],
            version=msg.seq,
            low_confidence=d.low_confidence,
            default_reading=d.default_reading,
        )

    def wake_or_spawn(self, thread_id: str, request_id: str) -> None:
        """Sync, called inside apply."""
        rt = self.rt
        if rt.supervisor.wake_if_live(thread_id, request_id, actor=ACTOR):
            return
        if rt.board.unsettled(thread_id):
            rt.supervisor.spawn(thread_id, seeded=True)
