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
    broadcast: bool = False  # a thread reply also shown in the channel (only with reply_to)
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


# ---------------------------------------------------------------------------
# The reducer. Rows carried by events are stored by reference: emitters always
# build a fresh copy of a row, and nothing mutates a row after it is applied.
# ---------------------------------------------------------------------------


def _settled(r: Request) -> bool:
    return r.status != "active" or (r.emitted is not None and r.emitted == r.version)


def apply(state: ChatState, event: object) -> None:
    """Fold one event into `state`. Uses nothing but the event. Derived fields on the
    event's payload rows are normalised in place, so the persisted event carries the row
    exactly as it is after the change; applying an already-normalised event is a no-op
    on those fields (rebuild from a trace gives identical state)."""
    typ: str = event.type  # type: ignore[attr-defined]
    p = event.payload  # type: ignore[attr-defined]
    t: float = event.t  # type: ignore[attr-defined]

    if typ == "message_logged":
        m: Message = p.message
        m.t = t
        state.messages[m.seq] = m
        state.next_seq = max(state.next_seq, m.seq + 1)
        if not m.is_agent:
            state.last_inbound_seq = max(state.last_inbound_seq, m.seq)
    elif typ == "message_classified":
        state.routed_seq = max(state.routed_seq, p.seq)
    elif typ == "request_created":
        r: Request = p.request
        r.created_t = t
        r.updated_t = t
        r.phase = "queued"
        r.settled = _settled(r)
        state.requests[r.id] = r
        state.threads.setdefault(r.thread_id, None)
    elif typ == "request_amended":
        r = p.request
        r.updated_t = t
        if r.status == "active" and r.emitted is not None:
            r.phase = "correcting"
        r.settled = _settled(r)
        state.requests[r.id] = r
    elif typ == "request_started":
        r = p.request
        if r.started_t is None:
            r.started_t = t
        r.updated_t = t
        r.phase = "working" if r.emitted is None else "correcting"
        r.settled = _settled(r)
        state.requests[r.id] = r
    elif typ == "request_restarted":
        r = p.request
        r.updated_t = t
        r.phase = "queued"
        r.settled = _settled(r)
        state.requests[r.id] = r
    elif typ == "request_cancelled":
        r = p.request
        r.status = "cancelled"
        r.phase = "cancelled"
        r.settled = True
        state.requests[r.id] = r
    elif typ == "request_failed":
        r = p.request
        r.status = "failed"
        r.phase = "failed"
        r.settled = True
        state.requests[r.id] = r
    elif typ == "reply_posted":
        m = p.message
        m.t = t
        r = p.request
        if p.kind in ("answer", "correction"):
            r.emitted = m.version
            r.last_reply_seq = m.seq
            r.phase = "answered"
            r.updated_t = t
        r.settled = _settled(r)
        state.messages[m.seq] = m
        state.next_seq = max(state.next_seq, m.seq + 1)
        state.requests[r.id] = r
    elif typ in ("agent_spawned", "agent_phase", "agent_folded"):
        a: AgentInfo = p.agent
        if a.phase == "idle":
            if a.idle_since_t is None:
                a.idle_since_t = t
        else:
            a.idle_since_t = None
        state.agents[a.id] = a
        if typ == "agent_spawned":
            state.threads[a.thread_id] = a.id
    elif typ in ("agent_retired", "agent_crashed"):
        a = p.agent
        a.live = False
        a.phase = "retired" if typ == "agent_retired" else "crashed"
        a.current_tool = None
        a.idle_since_t = None
        state.agents[a.id] = a
        if state.threads.get(a.thread_id) == a.id:
            state.threads[a.thread_id] = None
    # run_started, run_finished, agent_woken, tool_started, tool_finished, answer_drafted,
    # answer_submitted and gate_verdict change no rows.


def rebuild(events: list) -> dict[str, ChatState]:  # type: ignore[type-arg]
    """Fold a trace into fresh state, one ChatState per chat_id."""
    states: dict[str, ChatState] = {}
    for e in events:
        st = states.get(e.chat_id)
        if st is None:
            st = states[e.chat_id] = ChatState(chat_id=e.chat_id)
        apply(st, e)
    return states


class Board:
    """The requests and threads maps: a projection of the log, not a separate store (spec 4.3)."""

    def __init__(self, state: ChatState) -> None:
        self.state = state

    def get(self, request_id: str) -> Request:
        return self.state.requests[request_id]

    def candidates(self, now: float, window_s: float, cap: int = 12) -> list[Request]:
        out = [
            r
            for r in self.state.requests.values()
            if r.status == "active" and (not r.settled or now - r.updated_t <= window_s)
        ]
        # Every thread stays reachable however old it is, through its latest request: a message
        # can pick an old thread back up ("expand on what you told me earlier").
        tips: dict[str, Request] = {}
        for r in self.state.requests.values():
            if r.status == "active" and (r.thread_id not in tips or r.origin_seq > tips[r.thread_id].origin_seq):
                tips[r.thread_id] = r
        out.extend(t for t in tips.values() if all(t.id != r.id for r in out))
        out.sort(key=lambda r: (-r.updated_t, -r.origin_seq))
        return out[:cap]

    def thread_requests(self, thread_id: str) -> list[Request]:
        return [r for r in self.state.requests.values() if r.thread_id == thread_id]

    def unsettled(self, thread_id: str) -> list[Request]:
        return [r for r in self.thread_requests(thread_id) if r.status == "active" and not r.settled]

    def in_flight_dependents(self, request_id: str) -> list[Request]:
        """Active dependents with no answer yet, transitively (through in-flight dependents only:
        an answered dependent is left alone, so nothing below it has changed)."""
        out: list[Request] = []
        frontier = [request_id]
        while frontier:
            parent = frontier.pop(0)
            for r in self.state.requests.values():
                if r.depends_on == parent and r.status == "active" and r.emitted is None:
                    out.append(r)
                    frontier.append(r.id)
        out.sort(key=lambda r: r.origin_seq)
        return out

    def live_agent(self, thread_id: str) -> AgentInfo | None:
        aid = self.state.threads.get(thread_id)
        if aid is None:
            return None
        a = self.state.agents.get(aid)
        return a if a is not None and a.live else None
