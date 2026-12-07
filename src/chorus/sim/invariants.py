"""The invariant checker (spec 2, 8.2): a pure function over a recorded trace.

It rebuilds state with the same reducer, event by event, and asserts I1 to I12 and L1.
It reads nothing but the trace (and, for I5 and I11, the scenario's scripts and declared
failures). `mode` is 'sim', 'mock' or 'live'; live traces skip I5, I9 and I11, and only
simulator traces are held to L1.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from chorus.state import ChatState, apply

WORKING = ("thinking", "tool", "submitting")
DEFAULT_MAX_ACTIVE = 8
I5_SLACK_S = 0.25
I5_START_S = 0.05


@dataclass(frozen=True)
class Violation:
    invariant: str
    eid: int
    chat_id: str
    message: str

    def __str__(self) -> str:
        return f"{self.invariant} @eid {self.eid} [{self.chat_id}]: {self.message}"


class _Chat:
    """Per-chat bookkeeping while walking the trace."""

    def __init__(self, chat_id: str) -> None:
        self.state = ChatState(chat_id=chat_id)
        self.max_active = DEFAULT_MAX_ACTIVE
        self.submit_delay = 0.0
        self.last_eid = 0
        self.last_t = float("-inf")
        self.last_seq = 0
        self.inbound: list[int] = []
        self.classified: dict[int, tuple[int, str]] = {}  # seq -> (eid, kind)
        self.barriers: dict[tuple[str, int], int] = {}  # (request, stamp) -> barrier of latest submission
        self.submitted_t: dict[tuple[str, int], float] = {}
        self.barrier_wait: dict[str, float] = {}  # request -> total seconds between submit and verdict
        self.posted: dict[str, list[tuple[int, str, int]]] = {}  # request -> [(stamp, kind, seq)]
        self.terminal_replies: dict[str, int] = {}
        self.cancelled_by: dict[str, int] = {}
        self.created_t: dict[str, float] = {}
        self.first_started_t: dict[str, float] = {}
        self.disturbed: list[str] = []  # amended, bumped, cancelled, restarted or failed
        self.first_answer_t: dict[str, float] = {}
        self.finished: str | None = None
        self.final_eid = 0


def check(
    events: list[Any],
    mode: str = "sim",
    scenario: Any = None,
    bindings: dict[str, Any] | None = None,
) -> list[Violation]:
    """Return every violation in the trace. `events` are event objects (events.parse)."""
    mock = mode in ("sim", "mock")
    out: list[Violation] = []
    chats: dict[str, _Chat] = {}

    def bad(inv: str, e: Any, msg: str) -> None:
        out.append(Violation(inv, e.eid, e.chat_id, msg))

    for e in events:
        c = chats.get(e.chat_id)
        if c is None:
            c = chats[e.chat_id] = _Chat(e.chat_id)
        st = c.state
        typ = e.type
        p = e.payload

        # ---- I8: log integrity ----
        if e.eid <= c.last_eid:
            bad("I8", e, f"event id {e.eid} does not increase (previous {c.last_eid})")
        if e.t < c.last_t:
            bad("I8", e, f"t {e.t} decreases (previous {c.last_t})")
        c.last_eid, c.last_t, c.final_eid = max(c.last_eid, e.eid), max(c.last_t, e.t), e.eid

        if typ == "run_started":
            c.max_active = int(p.config.get("MAX_ACTIVE_THREADS_PER_CHAT", DEFAULT_MAX_ACTIVE))
            c.submit_delay = float(p.config.get("SUBMIT_DELAY_S", 0.0) or 0.0)
        elif typ == "run_finished":
            c.finished = p.reason
            if p.reason == "time_cap" and mode == "sim":
                bad("L1", e, "the run hit its time cap before reaching quiescence")

        elif typ == "message_logged":
            m = p.message
            if m.seq != c.last_seq + 1:
                bad("I8", e, f"seq {m.seq} does not follow {c.last_seq}")
            c.last_seq = max(c.last_seq, m.seq)
            if m.is_agent:
                bad("I1", e, "an agent message was logged outside reply_posted")
            else:
                c.inbound.append(m.seq)

        elif typ == "message_classified":
            if p.seq in c.classified:
                bad("I6", e, f"message {p.seq} classified twice")
            elif p.seq not in c.inbound:
                bad("I6", e, f"classified seq {p.seq} is not an inbound message")
            c.classified.setdefault(p.seq, (e.eid, p.kind))

        elif typ == "request_created":
            r = p.request
            c.created_t[r.id] = e.t
            kind = c.classified.get(r.origin_seq)
            if kind is not None and kind[1] == "CHATTER":
                bad("I6", e, f"message {r.origin_seq} was classified CHATTER but created {r.label}")
            if r.depends_on is not None:
                d = st.requests.get(r.depends_on)
                if d is None or d.thread_id != r.thread_id:
                    bad("I4", e, f"{r.label} depends on a request outside its thread")

        elif typ in ("request_amended", "request_cancelled", "request_restarted", "request_failed"):
            r = p.request
            if r.id not in c.disturbed:
                c.disturbed.append(r.id)
            prev = st.requests.get(r.id)
            if typ in ("request_amended", "request_cancelled"):
                kind = c.classified.get(p.seq)
                if kind is not None and kind[1] == "CHATTER":
                    bad("I6", e, f"message {p.seq} was classified CHATTER but changed {r.label}")
            if typ == "request_cancelled":
                c.cancelled_by[r.id] = p.seq
            terminal = typ in ("request_cancelled", "request_failed")
            if terminal and prev is not None and prev.status != "active":
                bad("I7", e, f"{r.label} was already {prev.status}")
            if typ == "request_failed" and mock and r.id not in _expected_failures(c, scenario, bindings):
                bad("I11", e, f"{r.label} failed ({p.reason}) and the scenario does not declare it")

        elif typ == "request_started":
            c.first_started_t.setdefault(p.request.id, e.t)

        elif typ == "answer_submitted":
            c.barriers[(p.request_id, p.stamp)] = p.barrier
            c.submitted_t[(p.request_id, p.stamp)] = e.t

        elif typ == "gate_verdict":
            t0 = c.submitted_t.get((p.request_id, p.stamp))
            if t0 is not None:
                c.barrier_wait[p.request_id] = c.barrier_wait.get(p.request_id, 0.0) + (e.t - t0)

        elif typ == "reply_posted":
            _check_reply(e, c, mock, bad)

        # ---- I7 (any event): a terminal status never changes ----
        row = getattr(p, "request", None)
        if row is not None and typ != "reply_posted":
            prev = st.requests.get(row.id)
            if prev is not None and prev.status != "active":
                new_status = {"request_cancelled": "cancelled", "request_failed": "failed"}.get(typ, row.status)
                if new_status != prev.status:
                    bad("I7", e, f"{row.label} went from {prev.status} to {new_status}")

        apply(st, e)

        # ---- I10 and I12, at every event ----
        if getattr(p, "agent", None) is not None:
            per_thread: dict[str, int] = {}
            working = 0
            for a in st.agents.values():
                if a.live:
                    per_thread[a.thread_id] = per_thread.get(a.thread_id, 0) + 1
                    if a.phase in WORKING:
                        working += 1
            for thread_id, n in per_thread.items():
                if n > 1:
                    bad("I10", e, f"thread {thread_id} has {n} live agents")
            if working > c.max_active:
                bad("I12", e, f"{working} agents are working; the cap is {c.max_active}")

    # ---- end of trace ----
    for chat_id, c in chats.items():
        st = c.state
        quiescent = c.finished == "quiescent"
        if mode == "sim" and c.finished is None:
            out.append(Violation("L1", c.final_eid, chat_id, "the trace has no run_finished event"))
        if quiescent:
            for seq in c.inbound:
                if seq not in c.classified:
                    out.append(Violation("I6", c.final_eid, chat_id, f"message {seq} was never classified"))
            for r in st.requests.values():
                if not r.settled:
                    out.append(
                        Violation(
                            "I3", c.final_eid, chat_id,
                            f"{r.label} is not settled at quiescence (version {r.version}, emitted {r.emitted})",
                        )
                    )
            for a in st.agents.values():
                if a.live and a.phase != "idle":
                    out.append(
                        Violation("I12", c.final_eid, chat_id, f"agent {a.id} is {a.phase} at quiescence, not idle")
                    )
        if mock and scenario is not None:
            out.extend(_check_i5(c, scenario, bindings))
    out.sort(key=lambda v: v.eid)
    return out


def _expected_failures(c: _Chat, scenario: Any, bindings: dict[str, Any] | None) -> list[str]:
    b = _binding(c, scenario, bindings)
    return b.expected_failures() if b is not None else []


def _binding(c: _Chat, scenario: Any, bindings: dict[str, Any] | None) -> Any:
    """The scenario binding for this chat: the one given, or one derived from the trace."""
    if scenario is None:
        return None
    chat_id = c.state.chat_id
    if bindings is not None and chat_id in bindings:
        return bindings[chat_id]
    from chorus.scenarios import ScenarioBinding

    specs = scenario.chat_specs()
    spec = next((s for s in specs if s.id == chat_id), specs[0] if len(specs) == 1 else None)
    if spec is None:
        return None
    b = ScenarioBinding(scenario, spec, chat_id)
    b.bind_from_messages(list(c.state.messages.values()))
    return b


def _canonical(r: Any, stamp: int) -> str:
    return f"{r.label}@{stamp}: " + "|".join(t.text for t in r.turns if t.seq <= stamp)


def _check_reply(e: Any, c: _Chat, mock: bool, bad: Any) -> None:
    st = c.state
    p = e.payload
    m = p.message
    kind = p.kind
    if m.seq != c.last_seq + 1:
        bad("I8", e, f"seq {m.seq} does not follow {c.last_seq}")
    c.last_seq = max(c.last_seq, m.seq)

    # ---- I1: attribution ----
    if not m.request_id:
        bad("I1", e, "reply has no request_id")
        return
    r = st.requests.get(m.request_id)  # the row before this reply
    if r is None:
        bad("I1", e, f"reply names unknown request {m.request_id}")
        return
    if m.reply_kind != kind or not m.is_agent:
        bad("I1", e, f"reply message is marked {m.reply_kind!r}, the event says {kind!r}")
    history = c.posted.setdefault(r.id, [])
    if kind == "answer" and m.reply_to != r.origin_seq:
        bad("I1", e, f"answer to {r.label} replies to {m.reply_to}, not its originating message {r.origin_seq}")
    elif kind == "correction":
        prev_seq = history[-1][2] if history else None
        if m.reply_to != prev_seq or prev_seq is None:
            bad("I1", e, f"correction to {r.label} replies to {m.reply_to}, not the previous answer {prev_seq}")
    elif kind == "cancel_ack" and m.reply_to != c.cancelled_by.get(r.id):
        bad("I1", e, f"cancel ack for {r.label} replies to {m.reply_to}, not the cancelling message")
    elif kind == "failure" and m.reply_to != r.origin_seq:
        bad("I1", e, f"failure for {r.label} replies to {m.reply_to}, not its originating message {r.origin_seq}")

    # ---- I6: nothing replies to chatter ----
    cls = c.classified.get(m.reply_to) if m.reply_to is not None else None
    if cls is not None and cls[1] == "CHATTER":
        bad("I6", e, f"a reply was posted to message {m.reply_to}, which was classified CHATTER")

    if kind in ("cancel_ack", "failure"):
        # ---- I7: one terminal reply ----
        c.terminal_replies[r.id] = c.terminal_replies.get(r.id, 0) + 1
        if c.terminal_replies[r.id] > 1:
            bad("I7", e, f"{r.label} has more than one cancel_ack or failure reply")
        if r.status == "active":
            bad("I7", e, f"{kind} posted for {r.label}, which is still active")
        return

    stamp = m.version
    if stamp is None:
        bad("I2", e, f"{kind} for {r.label} has no stamp")
        return

    # ---- I7: nothing after a terminal state ----
    if r.status != "active":
        bad("I7", e, f"{kind} posted for {r.label} after it was {r.status}")

    # ---- I2: no stale replies ----
    if stamp != r.version:
        bad("I2", e, f"{kind} for {r.label} has stamp {stamp} but the request is at version {r.version}")
    barrier = c.barriers.get((r.id, stamp))
    if barrier is None:
        bad("I2", e, f"{kind} for {r.label} stamp {stamp} has no answer_submitted event")
    else:
        late = [s for s in c.inbound if s <= barrier and s not in c.classified]
        if late:
            bad("I2", e, f"posted before messages {late} (at or below barrier {barrier}) were classified")

    # ---- I3: one outcome, monotonic ----
    if any(s == stamp for s, _, _ in history):
        bad("I3", e, f"second reply for ({r.label}, stamp {stamp})")
    elif history and stamp <= history[-1][0]:
        bad("I3", e, f"stamp {stamp} for {r.label} does not exceed the previous stamp {history[-1][0]}")
    if kind == "answer" and any(k == "answer" for _, k, _ in history):
        bad("I3", e, f"second answer for {r.label}")
    if kind == "correction" and not history:
        bad("I3", e, f"correction for {r.label} before any answer")
    history.append((stamp, kind, m.seq))

    # ---- I4: causal order ----
    if r.depends_on is not None:
        d = st.requests.get(r.depends_on)
        if d is not None and not d.settled:
            bad("I4", e, f"{r.label} posted while its dependency {d.label} is unsettled")

    # ---- I9: content matches stamp (mock) ----
    if mock:
        want = _canonical(r, stamp)
        if m.text != want:
            bad("I9", e, f"text {m.text!r} is not the canonical rendering {want!r}")

    if kind == "answer":
        c.first_answer_t.setdefault(r.id, e.t)


def _check_i5(c: _Chat, scenario: Any, bindings: dict[str, Any] | None) -> list[Violation]:
    """No head-of-line blocking: an undisturbed thread root that never waited for a slot is
    answered within its scripted work time, plus the barrier wait, plus slack."""
    out: list[Violation] = []
    b = _binding(c, scenario, bindings)
    if b is None:
        return out
    for r in c.state.requests.values():
        if r.thread_id != r.id or r.id in c.disturbed:
            continue
        created, started, answered = c.created_t.get(r.id), c.first_started_t.get(r.id), c.first_answer_t.get(r.id)
        if created is None or started is None or started - created > I5_START_S:
            continue  # it waited for a work slot (or never started)
        work = sum(b.script_for(r.id).steps)
        allowed = work + c.barrier_wait.get(r.id, 0.0) + c.submit_delay + I5_SLACK_S
        if answered is None:
            if c.finished == "quiescent":
                out.append(Violation("I5", c.final_eid, c.state.chat_id, f"{r.label} was never answered"))
            continue
        took = answered - created
        if took > allowed + 1e-9:
            out.append(
                Violation(
                    "I5", c.final_eid, c.state.chat_id,
                    f"{r.label} took {took:.3f} s; its script allows {allowed:.3f} s (head-of-line blocking)",
                )
            )
    return out
