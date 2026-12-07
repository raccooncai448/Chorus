"""Scenario assertion types (spec 10.1) and their evaluation over a run."""
from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from chorus.state import ChatState, rebuild

if TYPE_CHECKING:  # pragma: no cover
    from chorus.sim.runner import RunResult

WORKING_PHASES = ("thinking", "tool", "submitting")


class _A(BaseModel):
    model_config = ConfigDict(extra="forbid")

    def refs(self) -> list[str]:
        """Message ids this assertion mentions (validated by the scenario loader)."""
        out: list[str] = []
        for name in ("request", "message", "target"):
            v = getattr(self, name, None)
            if isinstance(v, str):
                out.append(v)
        out += list(getattr(self, "order", []) or [])
        return out


class ReplyOrder(_A):
    type: Literal["reply_order"]
    order: list[str]


class ReplyKinds(_A):
    type: Literal["reply_kinds"]
    request: str
    kinds: list[Literal["answer", "correction", "cancel_ack", "failure"]]


class ReplyCount(_A):
    type: Literal["reply_count"]
    request: str | None = None  # None: every reply in the run
    count: int


class VerdictCount(_A):
    type: Literal["verdict_count"]
    request: str
    verdict: Literal["ok", "stale", "duplicate", "dep_unsettled", "dropped"]
    count: int


class FinalStamp(_A):
    type: Literal["final_stamp"]
    request: str
    message: str


class Status(_A):
    type: Literal["status"]
    request: str
    status: Literal["active", "cancelled", "failed"]


class RequestCount(_A):
    type: Literal["request_count"]
    count: int


class NoReplyTo(_A):
    type: Literal["no_reply_to"]
    message: str


class DependsOn(_A):
    type: Literal["depends_on"]
    request: str
    target: str | None


class AgentCount(_A):
    type: Literal["agent_count"]
    request: str
    count: int


class Restarts(_A):
    type: Literal["restarts"]
    request: str
    count: int


class Flag(_A):
    type: Literal["flag"]
    request: str
    low_confidence: bool


class FoldCount(_A):
    type: Literal["fold_count"]
    request: str
    min: int


class MaxWorking(_A):
    type: Literal["max_working"]
    max: int


class StartOrder(_A):
    type: Literal["start_order"]
    order: list[str]


class SpeedupVsSerial(_A):
    type: Literal["speedup_vs_serial"]
    min: float


Assertion = Annotated[
    ReplyOrder | ReplyKinds | ReplyCount | VerdictCount | FinalStamp | Status | RequestCount | NoReplyTo | DependsOn | AgentCount | Restarts | Flag | FoldCount | MaxWorking | StartOrder | SpeedupVsSerial,
    Field(discriminator="type"),
]


class _Ctx:
    def __init__(self, result: RunResult) -> None:
        self.result = result
        self.events = result.events
        self.states: dict[str, ChatState] = rebuild(result.events)
        self.bindings = result.bindings

    def binding(self, mid: str) -> Any:
        for b in self.bindings.values():
            if b.has(mid):
                return b
        raise KeyError(f"unknown message id {mid}")

    def seq(self, mid: str) -> int | None:
        return self.binding(mid).seq_of(mid)

    def rid(self, mid: str) -> str:
        b = self.binding(mid)
        return f"{b.chat_id}:{b.seq_of(mid)}"

    def request(self, mid: str) -> Any:
        b = self.binding(mid)
        return self.states[b.chat_id].requests.get(self.rid(mid)) if b.chat_id in self.states else None

    def mid_of_request(self, request_id: str) -> str | None:
        chat_id, seq = request_id.rsplit(":", 1)
        b = self.bindings.get(chat_id)
        return b.mid_of(int(seq)) if b is not None else None

    def replies(self, mid: str | None = None) -> list[Any]:
        rid = self.rid(mid) if mid is not None else None
        return [
            e for e in self.events
            if e.type == "reply_posted" and (rid is None or e.payload.message.request_id == rid)
        ]


def evaluate_one(a: Any, c: _Ctx) -> str | None:
    """None if the assertion passes, else a one-line explanation."""
    if isinstance(a, ReplyOrder):
        got = [
            c.mid_of_request(e.payload.message.request_id)
            for e in c.replies()
            if e.payload.kind in ("answer", "correction")
        ]
        return None if got == a.order else f"reply order is {got}"
    if isinstance(a, ReplyKinds):
        kinds = [e.payload.kind for e in c.replies(a.request)]
        return None if kinds == list(a.kinds) else f"reply kinds of {a.request} are {kinds}"
    if isinstance(a, ReplyCount):
        n = len(c.replies(a.request))
        return None if n == a.count else f"{a.request or 'the run'} has {n} replies"
    if isinstance(a, VerdictCount):
        rid = c.rid(a.request)
        n = sum(
            1 for e in c.events
            if e.type == "gate_verdict" and e.payload.request_id == rid and e.payload.verdict == a.verdict
        )
        return None if n == a.count else f"{a.request} has {n} {a.verdict} verdicts"
    if isinstance(a, FinalStamp):
        r = c.request(a.request)
        want = c.seq(a.message)
        got_stamp = r.emitted if r is not None else None
        return None if r is not None and got_stamp == want else f"{a.request} emitted is {got_stamp}, wanted {want}"
    if isinstance(a, Status):
        r = c.request(a.request)
        got_status = r.status if r is not None else None
        return None if got_status == a.status else f"{a.request} status is {got_status}"
    if isinstance(a, RequestCount):
        n = sum(len(s.requests) for s in c.states.values())
        return None if n == a.count else f"{n} requests were created"
    if isinstance(a, NoReplyTo):
        b = c.binding(a.message)
        seq = b.seq_of(a.message)
        st = c.states[b.chat_id]
        if f"{b.chat_id}:{seq}" in st.requests:
            return f"{a.message} created a request"
        if any(m.reply_to == seq for m in st.messages.values()):
            return f"something replies to {a.message}"
        return None
    if isinstance(a, DependsOn):
        r = c.request(a.request)
        want_dep = c.rid(a.target) if a.target is not None else None
        got_dep = r.depends_on if r is not None else "<no request>"
        return None if got_dep == want_dep else f"{a.request} depends on {got_dep}, wanted {want_dep}"
    if isinstance(a, AgentCount):
        r = c.request(a.request)
        if r is None:
            return f"{a.request} created no request"
        ids = [
            e.payload.agent.id for e in c.events
            if e.type == "agent_spawned" and e.chat_id == r.chat_id and e.payload.agent.thread_id == r.thread_id
        ]
        return None if len(ids) == a.count else f"{len(ids)} agents served the thread of {a.request}"
    if isinstance(a, Restarts):
        r = c.request(a.request)
        got_n = r.restarts if r is not None else None
        return None if got_n == a.count else f"{a.request} restarts is {got_n}"
    if isinstance(a, Flag):
        r = c.request(a.request)
        got_flag = r.low_confidence if r is not None else None
        return None if got_flag == a.low_confidence else f"{a.request} low_confidence is {got_flag}"
    if isinstance(a, FoldCount):
        rid = c.rid(a.request)
        n = sum(1 for e in c.events if e.type == "agent_folded" and e.payload.request_id == rid)
        return None if n >= a.min else f"{a.request} has {n} folds"
    if isinstance(a, MaxWorking):
        worst = max_working(c.events)
        return None if worst <= a.max else f"{worst} agents were working at once"
    if isinstance(a, StartOrder):
        wanted = [c.rid(m) for m in a.order]
        seen: list[str] = []
        for e in c.events:
            if e.type == "request_started" and e.payload.request.id in wanted and e.payload.request.id not in seen:
                seen.append(e.payload.request.id)
        return None if seen == wanted else f"start order is {[c.mid_of_request(r) for r in seen]}"
    if isinstance(a, SpeedupVsSerial):
        from chorus.sim import metrics

        mine = metrics.compute(c.events).median_first_reply_s
        serial = c.result.serial_metrics().median_first_reply_s
        if mine is None or serial is None or mine <= 0:
            return "no replies to compare"
        ratio = serial / mine
        return None if ratio >= a.min else f"speedup vs serial is {ratio:.2f}"
    return f"unknown assertion {a!r}"


def max_working(events: list[Any]) -> int:
    """The most agents (per chat) ever in a working phase at once."""
    phases: dict[tuple[str, str], str] = {}
    worst = 0
    for e in events:
        agent = getattr(e.payload, "agent", None)
        if agent is None:
            continue
        phases[(e.chat_id, agent.id)] = agent.phase if agent.live else "gone"
        n = sum(1 for (chat, _), ph in phases.items() if chat == e.chat_id and ph in WORKING_PHASES)
        worst = max(worst, n)
    return worst


def evaluate(result: RunResult) -> list[str]:
    """Every failed assertion of the run's scenario, as 'type: explanation'."""
    c = _Ctx(result)
    out: list[str] = []
    for a in result.scenario.assertions:
        try:
            why = evaluate_one(a, c)
        except Exception as e:  # noqa: BLE001 - a missing request and the like: a failure, not a crash
            why = f"could not evaluate: {e!r}"
        if why is not None:
            out.append(f"{a.type}: {why}")
    return out
