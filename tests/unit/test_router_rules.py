"""Rules R1 to R3, validation and the non-destructive default: table-driven (spec 5.2, 8.6).
Also: the rules never contradict a scenario label."""
from __future__ import annotations

import pytest

from chorus.config import sim_settings
from chorus.ingest import mentions_assistant
from chorus.router import rules
from chorus.router.classifier import (
    Decision,
    HeuristicClassifier,
    Kind,
    belongs_to,
    default_decision,
    resolve_reply_to,
    validate,
)
from chorus.scenarios import list_scenarios, load_scenario
from chorus.sim import runner
from chorus.state import Board, Message
from tests.helpers import Trace

S = sim_settings()


def world():
    """Alice has R1 (answered at t=2), Bob has R2 (in flight), Carol's R3 is cancelled.
    seqs: 1 Alice, 2 Bob, 3 answer to R1, 4 Carol, 5 cancel by Carol, 6 ack."""
    t = Trace(start=False)
    r1 = t.new("Alice", "@agent BTC funding").id
    r2 = t.at(1.0).new("Bob", "@agent ETH price").id
    t.at(2.0).reply(r1)
    r3 = t.at(3.0).new("Carol", "@agent SOL price").id
    t.cancel(r3, "Carol")
    return t, r1, r2, r3


def message(t: Trace, sender: str, text: str, reply_to: int | None = None) -> Message:
    return Message(
        chat_id="c", seq=t.state.next_seq, sender=sender, text=text, reply_to=reply_to,
        mentions_agent=mentions_assistant(text),
    )


def cands(t: Trace, now: float = 10.0):
    return Board(t.state).candidates(now, S.CANDIDATE_WINDOW_S)


# ---- helpers ----


def test_resolve_reply_to_and_belongs_to():
    t, r1, _r2, r3 = world()
    t.amend(r1, "Dave", "include ETH")  # seq 7: a turn of R1 by a third party
    st = t.state
    assert resolve_reply_to(st, 1).id == r1  # the originating message
    assert resolve_reply_to(st, 3).id == r1  # one of its replies
    assert resolve_reply_to(st, 7).id == r1  # one of its turns
    assert resolve_reply_to(st, 6).id == r3  # the cancel ack
    assert resolve_reply_to(st, 5) is None and resolve_reply_to(st, None) is None and resolve_reply_to(st, 99) is None
    assert belongs_to(st.requests[r1], "Alice") and belongs_to(st.requests[r1], "Dave")
    assert not belongs_to(st.requests[r1], "Bob")


def test_assistant_mentions_chorus_and_the_legacy_agent_alias():
    for text in ("@Chorus what's ETH at?", "hey @chorus, price?", "(@CHORUS)", "@agent DOGE?", "ok @Agent: go", "ask @Chorus's view"):
        assert mentions_assistant(text), text
    for text in ("chorus is slow", "the agent is slow", "a@agent.com", "me@chorus.io", "@agents", "@choruses", "@@agent", "@@Chorus", "@Bob"):
        assert not mentions_assistant(text), text
    t, _r1, _r2, _r3 = world()
    for text in ("@Chorus DOGE price?", "@agent DOGE price?"):
        m = message(t, "Dave", text)
        assert m.mentions_agent
        assert rules.classify(m, cands(t), t.state, S, 10.0) is None  # requests exist: the classifier decides
        d = rules.classify(m, [], t.state, S, 10.0)
        assert d is not None and d.kind == Kind.NEW  # R3: nothing on the board yet
        assert HeuristicClassifier(t.state).decide(message(t, "Dave", text.replace("DOGE price?", "hello"))).kind == Kind.NEW


# ---- rules ----

RULE_CASES = [
    # (name, sender, text, reply_to, now, expected kind or None, expected target label)
    ("no R1: unaddressed, no part in anything", "Dave", "lol just open the app", None, 10.0, None, None),
    ("no R1: cancelled requests do not count", "Carol", "anyway", None, 10.0, None, None),
    ("no R1: own request too old", "Alice", "what a day", None, 2.0 + 46.0, None, None),
    ("R1 blocked by a recent own request", "Alice", "make it 30 days", None, 10.0, None, None),
    ("R1 blocked by reply-to a request", "Dave", "include ETH too", 1, 10.0, None, None),
    ("addressed with requests on the board: classifier", "Dave", "@agent DOGE price?", None, 10.0, None, None),
    ("R2 cancel by reply-to from the requester", "Bob", "never mind", 2, 10.0, Kind.CANCEL, "R2"),
    ("R2 cancel pattern variants", "Bob", "ah forget it", 2, 10.0, Kind.CANCEL, "R2"),
    ("R2 nevermind as one word", "Bob", "Nevermind!", 2, 10.0, Kind.CANCEL, "R2"),
    ("R2 @agent cancel with exactly one open request", "Bob", "@agent cancel that", None, 10.0, Kind.CANCEL, "R2"),
    ("R2 not by a non-requester", "Dave", "never mind", 2, 10.0, None, None),
    ("R2 bare cancel with exactly one open request", "Bob", "never mind", None, 10.0, Kind.CANCEL, "R2"),
    ("R2 not when aimed at another person", "Bob", "@Dave never mind", None, 10.0, None, None),
    ("R2 not when @agent but nothing open", "Alice", "@agent scrap that", None, 10.0, None, None),
    ("R2 not for an already cancelled target", "Carol", "never mind", 4, 10.0, None, None),
    ("no R3: addressed, nothing recent, older threads exist", "Dave", "@agent what's SOL at?", None, 10.0, None, None),
    ("no R3: addressed after own request went quiet", "Alice", "@agent AVAX price?", None, 100.0, None, None),
    ("R3 blocked by a recent own request", "Alice", "@agent and ETH", None, 10.0, None, None),
    ("R3 blocked by reply-to", "Dave", "@agent what about this", 3, 10.0, None, None),
]


@pytest.mark.parametrize("case", RULE_CASES, ids=[c[0] for c in RULE_CASES])
def test_rules(case):
    _, sender, text, reply_to, now, kind, label = case
    t, *_ = world()
    d = rules.classify(message(t, sender, text, reply_to), cands(t, now), t.state, S, now)
    if kind is None:
        assert d is None
        return
    assert d is not None and d.kind == kind and d.method == "rule" and d.confidence == 1.0
    assert (t.state.requests[d.target].label if d.target else None) == label


def test_r2_at_agent_needs_exactly_one_open_request():
    t, _r1, _r2, _r3 = world()
    t.new("Bob", "@agent AVAX price")  # Bob now has two open requests
    d = rules.classify(message(t, "Bob", "@agent cancel that"), cands(t), t.state, S, 10.0)
    assert d is None


# ---- validation ----


def test_validation_passes_a_good_decision_through():
    t, r1, r2, _r3 = world()
    for d, m in [
        (Decision(Kind.AMEND, r1, 0.9, "x", "model"), message(t, "Alice", "30 days")),
        (Decision(Kind.FOLLOW_UP, r2, 0.9, "x", "model"), message(t, "Bob", "same for SOL")),
        (Decision(Kind.CANCEL, r2, 0.9, "x", "model"), message(t, "Bob", "drop it")),
        (Decision(Kind.NEW, None, 0.9, "x", "model"), message(t, "Dave", "@agent hi")),
        (Decision(Kind.CHATTER, None, 0.9, "x", "model"), message(t, "Dave", "lol")),
    ]:
        assert validate(d, m, cands(t), t.state, S) == d


def test_validation_drops_a_stray_target_on_new_and_chatter():
    t, r1, *_ = world()
    out = validate(Decision(Kind.CHATTER, r1, 0.9, "x", "model"), message(t, "Dave", "lol"), cands(t), t.state, S)
    assert out.kind == Kind.CHATTER and out.target is None and out.method == "model"


@pytest.mark.parametrize("kind", [Kind.AMEND, Kind.FOLLOW_UP, Kind.CANCEL])
@pytest.mark.parametrize("target", ["missing", "cancelled", "none"])
def test_validation_target_must_be_a_candidate(kind, target):
    t, _r1, _r2, r3 = world()
    rid = {"missing": "c:99", "cancelled": r3, "none": None}[target]
    out = validate(Decision(kind, rid, 0.95, "x", "model"), message(t, "Dave", "do the thing"), cands(t), t.state, S)
    assert out.method == "default" and out.kind == Kind.CHATTER  # Dave has no part in anything


def test_validation_new_does_not_need_at_agent():
    # A message can be for the agent without the mention: the classifier decides.
    t, *_ = world()
    out = validate(Decision(Kind.NEW, None, 0.9, "x", "model"), message(t, "Dave", "SOL price?"), cands(t), t.state, S)
    assert out.kind == Kind.NEW and out.method == "model"
    # ... and an unsure, unaddressed NEW from someone with nothing open falls to CHATTER.
    out = validate(Decision(Kind.NEW, None, 0.4, "x", "model"), message(t, "Dave", "SOL price?"), cands(t), t.state, S)
    assert out.kind == Kind.CHATTER and out.method == "default"


def test_validation_cancel_needs_the_requester():
    t, _r1, r2, _r3 = world()
    out = validate(Decision(Kind.CANCEL, r2, 0.9, "x", "model"), message(t, "Alice", "never mind", 2), cands(t), t.state, S)
    assert out.kind == Kind.CHATTER and out.target is None


def test_validation_low_confidence_takes_the_default():
    t, r1, _r2, _r3 = world()
    d = Decision(Kind.AMEND, r1, 0.59, "maybe", "model")
    out = validate(d, message(t, "Zed", "also ETH"), cands(t), t.state, S)
    assert (out.kind, out.target, out.method, out.low_confidence) == (Kind.FOLLOW_UP, r1, "default", True)
    assert out.default_reading == "treated as a follow-up to R1" and out.confidence == 0.59
    at_threshold = Decision(Kind.AMEND, r1, 0.6, "sure", "model")
    assert validate(at_threshold, message(t, "Zed", "also ETH"), cands(t), t.state, S) == at_threshold


# ---- the default ----

DEFAULT_CASES = [
    # (name, sender, text, reply_to, proposed target, kind, target label, reading)
    ("@agent: a new request", "Dave", "@agent something", None, None, Kind.NEW, None, "treated as a new request"),
    ("reply-to wins over @agent", "Dave", "@agent something", 2, None, Kind.FOLLOW_UP, "R2", "treated as a follow-up to R2"),
    ("reply-to an active request", "Dave", "hmm", 2, None, Kind.FOLLOW_UP, "R2", "treated as a follow-up to R2"),
    ("reply-to an agent reply", "Dave", "hmm", 3, None, Kind.FOLLOW_UP, "R1", "treated as a follow-up to R1"),
    ("reply-to a cancelled request falls through", "Dave", "hmm", 4, None, Kind.CHATTER, None, None),
    ("the proposed valid target", "Dave", "hmm", None, "R1", Kind.FOLLOW_UP, "R1", "treated as a follow-up to R1"),
    ("a proposed cancelled target is ignored", "Dave", "hmm", None, "R3", Kind.CHATTER, None, None),
    ("the sender's one open request", "Bob", "hmm", None, None, Kind.FOLLOW_UP, "R2", "treated as a follow-up to R2"),
    ("a settled request is not 'open'", "Alice", "hmm", None, None, Kind.CHATTER, None, None),
    ("otherwise chatter", "Dave", "hmm", None, None, Kind.CHATTER, None, None),
]


@pytest.mark.parametrize("case", DEFAULT_CASES, ids=[c[0] for c in DEFAULT_CASES])
def test_default(case):
    _, sender, text, reply_to, proposed_label, kind, label, reading = case
    t, r1, r2, r3 = world()
    ids = {"R1": r1, "R2": r2, "R3": r3}
    proposed = Decision(Kind.AMEND, ids[proposed_label], 0.4, "p", "model") if proposed_label else None
    d = default_decision(message(t, sender, text, reply_to), cands(t), proposed, "why", t.state)
    assert d.kind == kind and d.method == "default" and d.reason == "why"
    assert (t.state.requests[d.target].label if d.target else None) == label
    assert d.default_reading == reading and d.low_confidence == (reading is not None)
    assert d.kind not in (Kind.AMEND, Kind.CANCEL)  # the default never alters or cancels


def test_default_with_two_open_requests_is_chatter():
    t, _r1, _r2, _r3 = world()
    t.new("Bob", "@agent AVAX price")
    d = default_decision(message(t, "Bob", "hmm"), cands(t), None, "why", t.state)
    assert d.kind == Kind.CHATTER


# ---- the heuristic for typed messages in a mock chat ----


def test_heuristic():
    t, r1, r2, _r3 = world()
    h = HeuristicClassifier(t.state)
    assert h.decide(message(t, "Dave", "@agent hi")).kind == Kind.NEW
    d = h.decide(message(t, "Dave", "include ETH", reply_to=3))
    assert (d.kind, d.target, d.method) == (Kind.AMEND, r1, "heuristic")
    d = h.decide(message(t, "Bob", "make it hourly"))
    assert (d.kind, d.target) == (Kind.AMEND, r2)
    assert h.decide(message(t, "Alice", "thanks")).kind == Kind.CHATTER  # her request is settled
    assert h.decide(message(t, "Carol", "hmm", reply_to=4)).kind == Kind.CHATTER  # cancelled target


# ---- rules against the scenario library ----


@pytest.mark.parametrize("name", list_scenarios())
def test_rules_never_contradict_a_scenario_label(name):
    """Run each scenario with the rules in shadow mode (computed against the live board at
    classification time, not applied). Every rule decision equals the scenario's label."""
    scenario = load_scenario(name)
    result = runner.run_scenario(scenario, shadow_rules=True)
    checked = fired = 0
    for chat_id, shadow in result.rule_shadow.items():
        b = result.bindings[chat_id]
        assert len(shadow) == len(scenario.chat_specs()[0].messages)
        for seq, d in shadow:
            checked += 1
            if d is None:
                continue
            fired += 1
            expect = b.by_id[b.mid_of(seq)].expect
            want_target = b.request_id(expect.target) if expect.target else None
            assert (d.kind.value, d.target) == (expect.kind, want_target), (
                f"{name} {b.mid_of(seq)}: rule says {d.kind.value} {d.target} ({d.reason}), "
                f"label says {expect.kind} {want_target}"
            )
    assert checked == len(scenario.all_messages())
    if name in ("worked_example", "burst", "chatter_heavy", "cancel_midflight"):
        assert fired > 0


# ---- replies anywhere down a chain stay in the thread ----


def test_new_by_reply_becomes_a_follow_up_in_that_thread():
    t, r1, _r2, _r3 = world()
    for reply_to in (1, 3):  # the question, the agent's answer
        m = message(t, "Dave", "@agent same for DOGE", reply_to=reply_to)
        d = validate(Decision(Kind.NEW, None, 0.9, "x", "model"), m, cands(t), t.state, S)
        assert (d.kind, d.target) == (Kind.FOLLOW_UP, r1)


def test_reply_chain_resolves_through_unrouted_messages():
    from chorus.router.classifier import resolve_reply_to

    t, r1, _r2, _r3 = world()
    chatter = message(t, "Dave", "nice", reply_to=3)  # chatter replying to R1's answer
    t.state.messages[chatter.seq] = chatter
    deeper = Message(chat_id="c", seq=chatter.seq + 1, sender="Erin", text="@agent and DOGE?", reply_to=chatter.seq, mentions_agent=True)
    assert resolve_reply_to(t.state, deeper.reply_to).id == r1
    d = validate(Decision(Kind.NEW, None, 0.9, "x", "model"), deeper, cands(t), t.state, S)
    assert (d.kind, d.target) == (Kind.FOLLOW_UP, r1)


def test_reply_target_is_a_candidate_however_old():
    t, r1, _r2, _r3 = world()
    old = Board(t.state).candidates(10_000.0, S.CANDIDATE_WINDOW_S)
    assert any(c.id == r1 for c in old)  # answered long ago, still reachable as its thread's latest request
    m = message(t, "Dave", "and for SOL?", reply_to=3)
    d = validate(Decision(Kind.FOLLOW_UP, r1, 0.9, "x", "model"), m, old, t.state, S)
    assert (d.kind, d.target) == (Kind.FOLLOW_UP, r1)
