"""Row models and ChatState (spec 4.2). `apply(chat_state, event)` is the only
code that mutates ChatState and uses nothing but the event."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ReplyKind = Literal["answer", "correction", "cancel_ack", "failure"]
TurnKind = Literal["create", "amend", "dep_changed"]
RequestStatus = Literal["active", "cancelled", "failed"]
RequestPhase = Literal["queued", "working", "correcting", "answered", "cancelled", "failed"]
AgentPhase = Literal["queued", "thinking", "tool", "submitting", "idle", "retired", "crashed"]


class Message(BaseModel):
    chat_id: str
    seq: int
    sender: str
    is_agent: bool = False
    text: str
    reply_to: int | None = None
    mentions_agent: bool = False
    request_id: str | None = None
    version: int | None = None
    reply_kind: ReplyKind | None = None
    t: float = 0.0


class Turn(BaseModel):
    seq: int
    sender: str
    text: str
    kind: TurnKind


class Request(BaseModel):
    id: str  # '<chat_id>:<seq of creating message>'
    label: str  # 'R1', 'R2', ... in creation order per chat
    chat_id: str
    thread_id: str
    depends_on: str | None = None
    origin_seq: int
    requester: str
    turns: list[Turn] = Field(default_factory=list)
    version: int
    emitted: int | None = None
    last_reply_seq: int | None = None
    status: RequestStatus = "active"
    phase: RequestPhase = "queued"
    settled: bool = False
    low_confidence: bool = False
    default_reading: str | None = None
    restarts: int = 0
    created_t: float = 0.0
    started_t: float | None = None
    updated_t: float = 0.0


class AgentInfo(BaseModel):
    id: str  # 'A1', 'A2', ... per chat
    chat_id: str
    thread_id: str
    live: bool = True
    phase: AgentPhase = "queued"
    current_request: str | None = None
    current_tool: str | None = None
    applied: dict[str, int] = Field(default_factory=dict)
    steps: int = 0
    input_tokens: int = 0
    idle_since_t: float | None = None


class ChatState(BaseModel):
    chat_id: str
    messages: dict[int, Message] = Field(default_factory=dict)
    requests: dict[str, Request] = Field(default_factory=dict)
    threads: dict[str, str | None] = Field(default_factory=dict)
    agents: dict[str, AgentInfo] = Field(default_factory=dict)
    routed_seq: int = 0
    last_inbound_seq: int = 0
    next_seq: int = 1
