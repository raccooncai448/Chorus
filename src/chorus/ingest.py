"""Ingest: log a person's message the instant it arrives, then queue it for the router (spec 5.1)."""
from __future__ import annotations

from typing import TYPE_CHECKING

from chorus import events as ev
from chorus.state import Message
from chorus.store import atomic

if TYPE_CHECKING:  # pragma: no cover
    from chorus.engine import ChatRuntime

AGENT_SENDER = "agent"


class BadMessage(ValueError):
    """The message cannot be accepted (HTTP 400)."""


@atomic
def post_message(rt: ChatRuntime, sender: str, text: str, reply_to: int | None = None) -> Message:
    state = rt.state
    if sender == AGENT_SENDER:
        raise BadMessage("the agent's replies are posted by the sequencer")  # rule R0
    if reply_to is not None and reply_to not in state.messages:
        raise BadMessage(f"reply_to {reply_to} is not a message in this chat")
    msg = Message(
        chat_id=rt.chat_id,
        seq=state.next_seq,
        sender=sender,
        text=text,
        reply_to=reply_to,
        mentions_agent="@agent" in text.lower(),
    )
    rt.store.emit(ev.make("message_logged", "ingest", rt.chat_id, message=msg))
    rt.router_queue.put_nowait(msg.seq)
    return msg
