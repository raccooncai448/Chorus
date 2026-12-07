"""Classifier protocol, the mock classifiers, validation and the non-destructive
default (spec 5.2, 6.4). LLMClassifier lives in llm_classifier.py."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from chorus.state import ChatState, Message, Request

if TYPE_CHECKING:  # pragma: no cover
    from chorus.config import Settings


class Kind(str, Enum):
    NEW = "NEW"
    AMEND = "AMEND"
    FOLLOW_UP = "FOLLOW_UP"
    CANCEL = "CANCEL"
    CHATTER = "CHATTER"


@dataclass
class Decision:
    kind: Kind
    target: str | None = None  # request id
    confidence: float = 1.0
    reason: str = ""
    method: str = "model"  # rule | model | oracle | heuristic | default
    # Set only by default_decision(); copied onto the request the router creates.
    low_confidence: bool = False
    default_reading: str | None = None


@runtime_checkable
class Classifier(Protocol):
    async def classify(self, msg: Message, cands: list[Request], recent: list[Message]) -> Decision: ...


# ---- helpers shared by rules, validation, the default and the heuristic ----


def resolve_reply_to(state: ChatState, reply_to: int | None) -> Request | None:
    """A reply_to seq resolves to a request if it is that request's origin_seq, the seq of one
    of its turns, or the seq of one of its replies. A reply to a message that belongs to no
    request (chatter inside a thread, say) resolves through that message's own reply_to, so a
    reply anywhere down a chain lands on the request the chain hangs from."""
    seen = 0
    while reply_to is not None and seen < 64:
        seen += 1
        m = state.messages.get(reply_to)
        if m is not None and m.is_agent and m.request_id is not None:
            return state.requests.get(m.request_id)
        # Latest first: a message that both created a follow-up and sits in a chain is its own request.
        for r in reversed(list(state.requests.values())):
            if r.origin_seq == reply_to or any(t.seq == reply_to for t in r.turns):
                return r
        reply_to = m.reply_to if m is not None else None
    return None


def with_reply_target(cands: list[Request], replied: Request | None) -> list[Request]:
    """The request a message replies to is always a candidate while it is active, however old."""
    if replied is None or replied.status != "active" or any(c.id == replied.id for c in cands):
        return cands
    return [*cands, replied]


def belongs_to(r: Request, sender: str) -> bool:
    """A request belongs to a sender if they are its requester or wrote one of its turns."""
    return r.requester == sender or any(t.sender == sender for t in r.turns)


def senders_active_unsettled(state: ChatState, sender: str) -> list[Request]:
    return [
        r for r in state.requests.values() if r.status == "active" and not r.settled and belongs_to(r, sender)
    ]


def _find(cands: list[Request], rid: str | None) -> Request | None:
    for c in cands:
        if c.id == rid:
            return c
    return None


# ---- validation and the default ----


def default_decision(
    msg: Message,
    cands: list[Request],
    proposed: Decision | None,
    reason: str,
    state: ChatState,
) -> Decision:
    """The non-destructive default: never alters or cancels an existing request."""
    conf = proposed.confidence if proposed is not None else 0.0

    def follow_up(t: Request) -> Decision:
        return Decision(
            Kind.FOLLOW_UP, t.id, conf, reason, "default", True, f"treated as a follow-up to {t.label}"
        )

    # A reply stays in the thread it was written in: reply-to outranks @Chorus.
    t = resolve_reply_to(state, msg.reply_to)
    if t is not None and t.status == "active":
        return follow_up(t)
    # The classifier named a request it would change or extend but was not sure how: adding a
    # follow-up to that request is the reading that alters nothing.
    if proposed is not None and proposed.target is not None:
        p = _find(cands, proposed.target)
        if p is not None and p.status == "active":
            return follow_up(p)
    if msg.mentions_agent:
        return Decision(Kind.NEW, None, conf, reason, "default", True, "treated as a new request")
    mine = senders_active_unsettled(state, msg.sender)
    if len(mine) == 1:
        return follow_up(mine[0])
    return Decision(Kind.CHATTER, None, conf, reason, "default")


def validate(d: Decision, msg: Message, cands: list[Request], state: ChatState, settings: Settings) -> Decision:
    """Always on, after any decision. May downgrade; the order of checks is the spec's."""
    replied = resolve_reply_to(state, msg.reply_to)
    cands = with_reply_target(cands, replied)
    target = _find(cands, d.target)
    if d.kind in (Kind.AMEND, Kind.FOLLOW_UP, Kind.CANCEL) and target is None:
        return default_decision(
            msg, cands, None, f"{d.kind.value} target is not a candidate ({d.reason})", state
        )
    if d.kind == Kind.CANCEL:
        assert target is not None
        if target.status != "active" or target.requester != msg.sender:
            return replace(
                d, kind=Kind.CHATTER, target=None, reason=f"CANCEL not from the requester ({d.reason})"
            )
    if d.confidence < settings.ROUTER_MIN_CONFIDENCE:
        return default_decision(msg, cands, d, f"low confidence {d.confidence:.2f} ({d.reason})", state)
    if d.kind == Kind.NEW and replied is not None and replied.status == "active":
        # A reply anywhere down a request's chain is handled in that thread, by the agent that
        # did the work: never as an unrelated new request.
        return replace(
            d, kind=Kind.FOLLOW_UP, target=replied.id, reason=f"reply in {replied.label}'s thread ({d.reason})"
        )
    if d.kind in (Kind.NEW, Kind.CHATTER) and d.target is not None:
        return replace(d, target=None)
    return d


# ---- mock classifiers (spec 6.4) ----


# No model in mock mode: an unaddressed question that names something the agent can look up.
_ASK_RE = re.compile(r"\b(btc|eth|sol|avax|doge|nvda|aapl|spy|price|trading at|volatility|returns?|news)\b", re.IGNORECASE)


class HeuristicClassifier:
    """For typed messages in a mock chat, which have no scenario label."""

    def __init__(self, state: ChatState) -> None:
        self.state = state

    async def classify(self, msg: Message, cands: list[Request], recent: list[Message]) -> Decision:
        return self.decide(msg)

    def decide(self, msg: Message) -> Decision:
        t = resolve_reply_to(self.state, msg.reply_to)
        if t is not None and t.status == "active":
            if msg.mentions_agent:
                return Decision(Kind.FOLLOW_UP, t.id, 1.0, f"addressed reply in {t.label}'s thread", "heuristic")
            return Decision(Kind.AMEND, t.id, 1.0, f"reply to {t.label}", "heuristic")
        if msg.mentions_agent:
            return Decision(Kind.NEW, None, 1.0, "mentions @Chorus", "heuristic")
        if _ASK_RE.search(msg.text) and "?" in msg.text:
            return Decision(Kind.NEW, None, 1.0, "an unaddressed market-data question", "heuristic")
        mine = senders_active_unsettled(self.state, msg.sender)
        if len(mine) == 1:
            return Decision(Kind.AMEND, mine[0].id, 1.0, f"sender's only open request {mine[0].label}", "heuristic")
        return Decision(Kind.CHATTER, None, 1.0, "not addressed to the agent", "heuristic")


class OracleClassifier:
    """Returns the scenario's label for the message. `binding` is a
    chorus.scenarios.ScenarioBinding (duck-typed: label_for(seq), latency_for(seq))."""

    def __init__(self, binding: Any, fallback: Classifier | None = None, speed: float = 1.0) -> None:
        self.binding = binding
        self.fallback = fallback
        self.speed = speed

    async def classify(self, msg: Message, cands: list[Request], recent: list[Message]) -> Decision:
        label = self.binding.label_for(msg.seq)
        if label is None:
            if self.fallback is None:
                return Decision(Kind.CHATTER, None, 1.0, "no scenario label", "oracle")
            return await self.fallback.classify(msg, cands, recent)
        latency = self.binding.latency_for(msg.seq) / self.speed
        if latency > 0:
            await asyncio.sleep(latency)
        kind, target, confidence = label
        return Decision(Kind(kind), target, confidence, "scenario label", "oracle")
