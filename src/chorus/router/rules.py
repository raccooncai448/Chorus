"""Router rules R1 to R3 (spec 5.2): settle the easy cases with no model call.
On in live mode, off in the simulator (the oracle decides there)."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from chorus.router.classifier import Decision, Kind, belongs_to, resolve_reply_to, senders_active_unsettled
from chorus.state import ChatState, Message, Request

if TYPE_CHECKING:  # pragma: no cover
    from chorus.config import Settings

# An @mention of somebody other than the assistant: the message is aimed at that person.
OTHER_MENTION_RE = re.compile(r"(?<![\w@])@(?!chorus\b|agent\b)\w+", re.IGNORECASE)
CANCEL_RE = re.compile(r"\b(never\s?mind|cancel that|forget it|scrap that)\b", re.IGNORECASE)


_FILLER_RE = re.compile(r"@chorus\b|@agent\b|\b(?:actually|ok|okay|oh|ah|please|pls|sorry|chorus)\b|[^\w\s]", re.IGNORECASE)


def _bare_cancel(text: str) -> bool:
    """The message is little more than the cancel phrase itself ("never mind, cancel that"),
    so it is not aimed at a person or at one request among several ("never mind Bob, I was
    thinking of the other one" goes to the classifier)."""
    if OTHER_MENTION_RE.search(text):
        return False
    rest = _FILLER_RE.sub(" ", CANCEL_RE.sub(" ", text))
    return len(rest.split()) <= 1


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

    # (The spec's R1, "no @agent means chatter", is gone: a message can be for the agent without
    # the mention, so every unaddressed message goes to the classifier.)

    # R2: an explicit cancel from the requester.
    if CANCEL_RE.search(msg.text):
        target: Request | None = None
        if replied is not None:
            target = replied
        elif msg.mentions_agent or _bare_cancel(msg.text):
            # Addressed to the assistant, or to nobody in particular: with exactly one request
            # of the sender's still in flight, "never mind" can only mean that one.
            mine = senders_active_unsettled(state, msg.sender)
            if len(mine) == 1:
                target = mine[0]
        if target is not None and target.status == "active" and target.requester == msg.sender:
            return Decision(Kind.CANCEL, target.id, 1.0, f"R2: cancel of {target.label} by its requester", "rule")

    # (The spec's R3, "addressed, not a reply, nothing recent to amend means NEW", is gone too:
    # such a message may pick an older thread back up, which only the classifier can tell.) The
    # one exception costs nothing: with no request on the board at all, there is nothing to continue.
    if msg.mentions_agent and msg.reply_to is None and not recent and not cands:
        return Decision(Kind.NEW, None, 1.0, "R3: addressed to the agent, no requests yet", "rule")

    return None
