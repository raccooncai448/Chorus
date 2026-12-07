"""Batch classification: several waiting messages in one model call, applied one at a time."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from chorus.router.classifier import Decision, Kind
from chorus.router.llm_classifier import ClassifierError, parse_batch
from chorus.router.prompts import BATCH_SYSTEM_PROMPT, SYSTEM_PROMPT, render_batch_user_content
from chorus.state import Message
from tests.helpers import with_engine


class Stub:
    """A classifier with scripted answers. `batches` are returned by classify_batch in turn
    (an exception is raised); `singles` maps seq -> Decision for classify."""

    def __init__(self, batches=(), singles=None):
        self.batches = list(batches)
        self.singles = singles or {}
        self.batch_calls: list[list[int]] = []
        self.single_calls: list[int] = []

    async def classify(self, msg, cands, recent):
        self.single_calls.append(msg.seq)
        await asyncio.sleep(1.0)
        return self.singles.get(msg.seq, Decision(Kind.CHATTER, None, 0.9))

    async def classify_batch(self, msgs, cands, recent):
        self.batch_calls.append([m.seq for m in msgs])
        await asyncio.sleep(1.0)
        out = self.batches.pop(0)
        if isinstance(out, BaseException):
            raise out
        return out


def run(stub, texts, overrides=None):
    async def body(engine):
        events = []
        engine.subscribe(events.append)
        rt = engine.create_chat(
            "c", classifier_factory=lambda rt: stub, rules=True, overrides={"ROUTER_BATCH": 10, **(overrides or {})}
        )
        for sender, text in texts:
            rt.post_message(sender, text)
        await asyncio.sleep(60.0)
        return [(e.payload.seq, e.payload.kind, e.payload.target, e.payload.method) for e in events if e.type == "message_classified"], rt.state

    return with_engine(body)


def test_a_burst_is_one_call_and_a_later_message_can_amend_an_earlier_one():
    stub = Stub(batches=[[
        Decision(Kind.NEW, None, 0.95),
        Decision(Kind.AMEND, "c:1", 0.9),  # "message 1": the request message 1 creates
        Decision(Kind.NEW, None, 0.95),
        Decision(Kind.CHATTER, None, 0.9),
    ]])
    got, state = run(stub, [
        ("Alice", "@Chorus summarize BTC this week"), ("Alice", "actually make it 30 days"),
        ("Bob", "@Chorus what's ETH at?"), ("Carol", "lol"),
    ])
    assert stub.batch_calls == [[1, 2, 3, 4]] and stub.single_calls == []
    assert got == [(1, "NEW", None, "rule"), (2, "AMEND", "c:1", "model"), (3, "NEW", None, "model"), (4, "CHATTER", None, "model")]
    assert [t.text for t in state.requests["c:1"].turns] == ["@Chorus summarize BTC this week", "actually make it 30 days"]
    assert set(state.requests) == {"c:1", "c:3"}


def test_a_single_waiting_message_is_not_batched():
    stub = Stub(singles={3: Decision(Kind.NEW, None, 0.95)})  # seq 2 is the answer to the first

    async def body(engine):
        rt = engine.create_chat("c", classifier_factory=lambda rt: stub, rules=True, overrides={"ROUTER_BATCH": 10})
        rt.post_message("Alice", "@Chorus one")
        await asyncio.sleep(5.0)
        rt.post_message("Bob", "@Chorus two")
        await asyncio.sleep(30.0)

    with_engine(body)
    assert stub.batch_calls == [] and stub.single_calls == [3]


def test_when_a_decision_is_applied_differently_the_rest_is_classified_again():
    # Message 2's low-confidence AMEND becomes the non-destructive follow-up, so what the model
    # assumed for messages 3 and 4 no longer holds: they go back to the classifier.
    stub = Stub(batches=[
        [Decision(Kind.NEW, None, 0.95), Decision(Kind.AMEND, "c:1", 0.3), Decision(Kind.CHATTER, None, 0.9), Decision(Kind.CHATTER, None, 0.9)],
        [Decision(Kind.NEW, None, 0.95), Decision(Kind.CHATTER, None, 0.9)],
    ])
    got, state = run(stub, [("Alice", "@Chorus a"), ("Alice", "hmm make it b maybe"), ("Bob", "@Chorus c"), ("Carol", "d")])
    assert stub.batch_calls == [[1, 2, 3, 4], [3, 4]] and stub.single_calls == []
    assert got == [(1, "NEW", None, "rule"), (2, "FOLLOW_UP", "c:1", "default"), (3, "NEW", None, "model"), (4, "CHATTER", None, "model")]
    assert len(state.requests["c:1"].turns) == 1  # never amended


def test_a_rule_outranks_the_batch_label():
    stub = Stub(batches=[
        [Decision(Kind.NEW, None, 0.95), Decision(Kind.CHATTER, None, 0.9), Decision(Kind.CHATTER, None, 0.9)],
    ], singles={3: Decision(Kind.CHATTER, None, 0.9)})
    got, state = run(stub, [("Alice", "@Chorus a"), ("Alice", "never mind"), ("Bob", "ok")])
    assert got[:2] == [(1, "NEW", None, "rule"), (2, "CANCEL", "c:1", "rule")]
    assert got[2] == (3, "CHATTER", None, "model") and stub.single_calls == [3]  # re-classified after the divergence
    assert state.requests["c:1"].status == "cancelled"


def test_a_failed_batch_falls_back_to_one_at_a_time_without_retrying_the_batch():
    stub = Stub(batches=[ClassifierError("bad reply")], singles={2: Decision(Kind.NEW, None, 0.95), 3: Decision(Kind.AMEND, "c:2", 0.9)})
    got, _state = run(stub, [("Alice", "@Chorus a"), ("Bob", "@Chorus b"), ("Bob", "make it c")])
    assert stub.batch_calls == [[1, 2, 3]] and stub.single_calls == [2, 3]
    assert got == [(1, "NEW", None, "rule"), (2, "NEW", None, "model"), (3, "AMEND", "c:2", "model")]


def test_messages_are_always_applied_in_order_and_batches_are_capped():
    n = 7
    stub = Stub(batches=[[Decision(Kind.NEW, None, 0.95)] * 3, [Decision(Kind.NEW, None, 0.95)] * 3], singles={7: Decision(Kind.NEW, None, 0.95)})
    got, _ = run(stub, [(f"T{i}", f"@Chorus ask {i}") for i in range(1, n + 1)], overrides={"ROUTER_BATCH": 3})
    assert [g[0] for g in got] == list(range(1, n + 1))
    assert stub.batch_calls == [[1, 2, 3], [4, 5, 6]] and stub.single_calls == [7]


# ---- parsing the model's reply ----


def msgs(n):
    return [Message(chat_id="c", seq=i, sender="Alice", text=f"m{i}", mentions_agent=False) for i in range(1, n + 1)]


def reply(rows, stop="tool_use"):
    return SimpleNamespace(stop_reason=stop, content=[SimpleNamespace(type="tool_use", name="classify_batch", input={"decisions": rows})])


def row(seq, kind, target=None, confidence=0.9):
    return {"seq": seq, "kind": kind, "target": target, "confidence": confidence}


def test_parse_batch_resolves_a_message_reference_to_the_request_it_will_create():
    out = parse_batch(reply([row(1, "NEW"), row(2, "AMEND", "message 1"), row(3, "FOLLOW_UP", "M1"), row(4, "CHATTER")]), msgs(4), [])
    assert [(d.kind, d.target) for d in out] == [(Kind.NEW, None), (Kind.AMEND, "c:1"), (Kind.FOLLOW_UP, "c:1"), (Kind.CHATTER, None)]


@pytest.mark.parametrize("rows", [
    pytest.param([row(1, "NEW")], id="too-few"),
    pytest.param([row(2, "NEW"), row(1, "NEW")], id="out-of-order"),
    pytest.param([row(1, "CHATTER"), row(2, "AMEND", "message 1")], id="reference-to-a-message-that-creates-nothing"),
    pytest.param([row(1, "NEW"), row(2, "AMEND", "message 2")], id="reference-to-itself"),
    pytest.param([row(1, "NEW"), row(2, "AMEND", "R9")], id="unknown-label"),
    pytest.param([row(1, "NEW"), row(2, "AMEND", None)], id="amend-without-target"),
    pytest.param([row(1, "NEW"), row(2, "NOPE")], id="unknown-kind"),
])
def test_parse_batch_rejects_anything_else(rows):
    with pytest.raises(ClassifierError):
        parse_batch(reply(rows), msgs(2), [])


def test_batch_prompt_shares_the_rules_and_lists_every_message():
    assert BATCH_SYSTEM_PROMPT.split("# Several new messages at once")[0] == SYSTEM_PROMPT.split("Call classify exactly once")[0]
    text = render_batch_user_content(msgs(3), [], [])
    assert text.count("<message seq=") == 3 and "Classify all 3 new messages" in text
