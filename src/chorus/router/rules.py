"""Router rules R1 to R3 (spec 5.2): settle the easy cases with no model call.
On in live mode, off in the simulator (the oracle decides there)."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from chorus.router.classifier import Decision, Kind, belongs_to, resolve_reply_to, senders_active_unsettled
from chorus.state import ChatState, Message, Request

if TYPE_CHECKING:  # pragma: no cover
    from chorus.config import Settings

CANCEL_RE = re.compile(r"\b(never\s?mind|cancel that|forget it|scrap that)\b", re.IGNORECASE)


def _recent_active(state: ChatState, sender: str, now: float, window_s: float) -> list[Request]:
    return [
        r
        for r in state.requests.values()
        if r.status == "active" and belongs_to(r, sender) and now - r.updated_t <= window_s
    ]


def classify(msg: Message, cands: list[Request], state: ChatState, settings: Settings, now: float) -> Decision | None:
    """Return a Decision if a rule fires, else None (the classifier decides)."""
    replied = resolve_reply_to(state, msg.reply_to)
    recent = _recent_active(state, msg.sender, now, settings.AMEND_WINDOW_S)

    # R1: not addressed, not a reply to a request, and the sender has nothing recent of their own.
    if not msg.mentions_agent and replied is None and not recent:
        return Decision(Kind.CHATTER, None, 1.0, "R1: not addressed to the agent", "rule")

    # R2: an explicit cancel from the requester.
    if CANCEL_RE.search(msg.text):
        target: Request | None = None
        if replied is not None:
            target = replied
        elif msg.mentions_agent:
            mine = senders_active_unsettled(state, msg.sender)
            if len(mine) == 1:
                target = mine[0]
        if target is not None and target.status == "active" and target.requester == msg.sender:
            return Decision(Kind.CANCEL, target.id, 1.0, f"R2: cancel of {target.label} by its requester", "rule")

    # R3: addressed, not a reply, and nothing recent it could be amending.
    if msg.mentions_agent and msg.reply_to is None and not recent:
        return Decision(Kind.NEW, None, 1.0, "R3: addressed to the agent, nothing recent to amend", "rule")

    return None
