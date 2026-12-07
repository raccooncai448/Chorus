"""Event envelope and typed payloads (spec 4.1). This is the wire format for
the store, the API, the WebSocket and trace files.

Every event is `{eid, chat_id, t, ts, type, actor, payload}`. Build one with
`make(type, actor, chat_id, **payload)`; the store fills eid, t and ts.
Events that change a request carry the full row after the change in
`payload.request`; events that change an agent carry it in `payload.agent`.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field, TypeAdapter

from chorus.state import AgentInfo, Message, ReplyKind, Request

ClassKind = Literal["NEW", "AMEND", "FOLLOW_UP", "CANCEL", "CHATTER"]
Method = Literal["rule", "model", "oracle", "heuristic", "default"]
VerdictKind = Literal["ok", "stale", "duplicate", "dep_unsettled", "dropped"]


class _P(BaseModel):
    pass


class RunStartedP(_P):
    scenario: str | None = None
    mode: str  # 'sim' | 'mock' | 'live'
    seed: int | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class RunFinishedP(_P):
    reason: Literal["quiescent", "time_cap"]


class MessageLoggedP(_P):
    message: Message


class MessageClassifiedP(_P):
    seq: int
    kind: ClassKind
    target: str | None = None  # request id
    confidence: float = 1.0
    method: Method
    reason: str = ""
    latency_ms: float = 0.0


class RequestCreatedP(_P):
    request: Request


class RequestAmendedP(_P):
    request: Request
    by: str
    seq: int
    cause: Literal["message", "dependency"]


class RequestStartedP(_P):
    request: Request
    agent_id: str


class RequestRestartedP(_P):
    request: Request
    agent_id: str


class RequestCancelledP(_P):
    request: Request
    by: str
    seq: int


class RequestFailedP(_P):
    request: Request
    reason: str


class AgentSpawnedP(_P):
    agent: AgentInfo
    seeded: bool


class AgentWokenP(_P):
    agent_id: str
    request_id: str


class AgentPhaseP(_P):
    agent: AgentInfo


class AgentFoldedP(_P):
    agent: AgentInfo
    request_id: str
    from_version: int
    to_version: int


class AgentRetiredP(_P):
    agent: AgentInfo
    reason: Literal["idle", "context"]


class AgentCrashedP(_P):
    agent: AgentInfo
    error: str


class ToolStartedP(_P):
    agent_id: str
    request_id: str
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)


class ToolFinishedP(_P):
    agent_id: str
    request_id: str
    tool: str
    ms: float
    ok: bool


class AnswerDraftedP(_P):
    agent_id: str
    request_id: str
    stamp: int


class AnswerSubmittedP(_P):
    agent_id: str
    request_id: str
    stamp: int
    barrier: int


class GateVerdictP(_P):
    request_id: str
    stamp: int
    version: int
    verdict: VerdictKind
    dep: str | None = None


class ReplyPostedP(_P):
    message: Message
    request: Request
    kind: ReplyKind


class _Envelope(BaseModel):
    eid: int = 0
    chat_id: str
    t: float = 0.0
    ts: str = ""
    actor: str  # ingest | router | agent:<id> | sequencer | supervisor | system


def _ev(name: str, payload_cls: type[_P]) -> type[_Envelope]:
    cls = type(
        "".join(p.capitalize() for p in name.split("_")),
        (_Envelope,),
        {"__annotations__": {"type": Literal[name], "payload": payload_cls}, "type": name},  # type: ignore[valid-type]
    )
    cls.__module__ = __name__
    return cls


PAYLOADS: dict[str, type[_P]] = {
    "run_started": RunStartedP,
    "run_finished": RunFinishedP,
    "message_logged": MessageLoggedP,
    "message_classified": MessageClassifiedP,
    "request_created": RequestCreatedP,
    "request_amended": RequestAmendedP,
    "request_started": RequestStartedP,
    "request_restarted": RequestRestartedP,
    "request_cancelled": RequestCancelledP,
    "request_failed": RequestFailedP,
    "agent_spawned": AgentSpawnedP,
    "agent_woken": AgentWokenP,
    "agent_phase": AgentPhaseP,
    "agent_folded": AgentFoldedP,
    "agent_retired": AgentRetiredP,
    "agent_crashed": AgentCrashedP,
    "tool_started": ToolStartedP,
    "tool_finished": ToolFinishedP,
    "answer_drafted": AnswerDraftedP,
    "answer_submitted": AnswerSubmittedP,
    "gate_verdict": GateVerdictP,
    "reply_posted": ReplyPostedP,
}

EVENT_CLASSES: dict[str, type[_Envelope]] = {name: _ev(name, p) for name, p in PAYLOADS.items()}

# The discriminated union, for parsing and for JSON Schema export.
Event = Annotated[Union[tuple(EVENT_CLASSES.values())], Field(discriminator="type")]  # type: ignore[valid-type]  # noqa: UP007
_adapter: TypeAdapter[Any] = TypeAdapter(Event)  # type: ignore[arg-type]  # a runtime-built union


def make(type: str, actor: str, chat_id: str, **payload: Any) -> Any:
    """Build an event; eid, t and ts are filled in by the store at emit."""
    return EVENT_CLASSES[type](chat_id=chat_id, actor=actor, payload=PAYLOADS[type](**payload))


def parse(obj: dict[str, Any] | str) -> Any:
    return _adapter.validate_json(obj) if isinstance(obj, str) else _adapter.validate_python(obj)


def json_schema() -> dict[str, Any]:
    return _adapter.json_schema()
