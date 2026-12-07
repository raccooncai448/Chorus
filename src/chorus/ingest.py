"""Ingest: log a person's message the instant it arrives, then queue it for the router (spec 5.1)."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from chorus import events as ev
from chorus.state import Message
from chorus.store import atomic

if TYPE_CHECKING:  # pragma: no cover
    from chorus.engine import ChatRuntime

AGENT_SENDER = "agent"  # the wire value; people see the assistant as Chorus
ASSISTANT_NAME = "Chorus"
# @Chorus, or the legacy alias @agent: case-insensitive and word-bounded, so "a@agent.com",
# "@@agent" and "@agents" are not mentions.
AGENT_MENTION_RE = re.compile(r"(?<![\w@])@(?:chorus|agent)(?!\w)", re.IGNORECASE)


def mentions_assistant(text: str) -> bool:
    """Does the text @mention the assistant (@Chorus or @agent)?"""
    return AGENT_MENTION_RE.search(text) is not None


class BadMessage(ValueError):
    """The message cannot be accepted (HTTP 400)."""


@atomic
def post_message(
    rt: ChatRuntime, sender: str, text: str, reply_to: int | None = None, broadcast: bool = False
) -> Message:
    state = rt.state
    if sender == AGENT_SENDER:
        raise BadMessage("Chorus's replies are posted by the sequencer")  # rule R0
    if reply_to is not None and reply_to not in state.messages:
        raise BadMessage(f"reply_to {reply_to} is not a message in this chat")
    msg = Message(
        chat_id=rt.chat_id,
        seq=state.next_seq,
        sender=sender,
        text=text,
        reply_to=reply_to,
        broadcast=broadcast and reply_to is not None,
        mentions_agent=mentions_assistant(text),
    )
    rt.store.emit(ev.make("message_logged", "ingest", rt.chat_id, message=msg))
    rt.router_queue.put_nowait(msg.seq)
    return msg
