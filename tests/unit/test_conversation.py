"""Conversation: queueing, flush order, tool results, validation and seeding (spec 5.3)."""
from __future__ import annotations

import pytest

from chorus.agents.brain import Conversation, ConversationError, render_turn
from tests.helpers import Trace


def tool_use(i, name="get_price"):
    return {"type": "tool_use", "id": i, "name": name, "input": {}}


def test_flush_builds_user_message_with_results_before_text():
    c = Conversation()
    c.queue_text("[New request R1, message 1, from Alice] BTC?")
    c.flush()
    c.validate()
    c.add_assistant([{"type": "text", "text": "let me look"}, tool_use("t1"), tool_use("t2")])
    assert c.open_tool_ids == ["t1", "t2"]
    c.queue_text("[R1, message 3, from Alice] and ETH")  # queued before the results arrive
    c.add_tool_result("t2", "42")
    c.add_tool_result("t1", "oops", is_error=True)
    c.flush()
    c.validate()
    last = c.messages[-1]
    assert last["role"] == "user"
    assert [b["type"] for b in last["content"]] == ["tool_result", "tool_result", "text"]
    assert last["content"][1] == {"type": "tool_result", "tool_use_id": "t1", "content": "oops", "is_error": True}
    assert "is_error" not in last["content"][0]
    assert not c.has_pending and c.open_tool_ids == []


def test_adjacent_user_content_is_merged_and_roles_alternate():
    c = Conversation()
    c.queue_text("one")
    c.flush()
    c.queue_text("two")
    c.queue_text("three")
    c.flush()
    assert len(c.messages) == 1
    assert [b["text"] for b in c.messages[0]["content"]] == ["one", "two\nthree"]
    c.flush()  # nothing pending: no empty message
    assert len(c.messages) == 1
    c.validate()


def test_validate_rejects_unanswered_tool_calls():
    c = Conversation()
    c.queue_text("go")
    c.flush()
    c.add_assistant([tool_use("t1"), tool_use("t2")])
    c.add_tool_result("t1", "ok")
    c.queue_text("an update")
    c.flush()
    with pytest.raises(ConversationError):
        c.validate()
    c.close_open_tools("Interrupted: this request ended.")
    c.flush()
    c.validate()
    blocks = c.messages[-1]["content"]
    assert [b["type"] for b in blocks] == ["tool_result", "tool_result", "text"]
    assert blocks[1]["is_error"] and blocks[1]["content"] == "Interrupted: this request ended."


def test_validate_structure_errors():
    c = Conversation()
    with pytest.raises(ConversationError, match="empty"):
        c.validate()
    c.messages = [{"role": "assistant", "content": [{"type": "text", "text": "hi"}]}]
    with pytest.raises(ConversationError, match="first message"):
        c.validate()
    c.messages = [
        {"role": "user", "content": [{"type": "text", "text": "a"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "b"}]},
    ]
    with pytest.raises(ConversationError, match="last message"):
        c.validate()
    c.messages = [
        {"role": "user", "content": [{"type": "text", "text": "a"}]},
        {"role": "user", "content": [{"type": "text", "text": "b"}]},
    ]
    with pytest.raises(ConversationError, match="same role"):
        c.validate()
    c.messages = [
        {"role": "user", "content": [{"type": "text", "text": "a"}]},
        {"role": "assistant", "content": [tool_use("t1")]},
        {"role": "user", "content": [{"type": "text", "text": "b"}, {"type": "tool_result", "tool_use_id": "t1", "content": "x"}]},
    ]
    with pytest.raises(ConversationError, match="tool_result after text"):
        c.validate()
    c.messages[2]["content"] = [{"type": "tool_result", "tool_use_id": "zzz", "content": "x"}]
    with pytest.raises(ConversationError, match="do not match"):
        c.validate()
    c.messages[2]["content"] = [
        {"type": "tool_result", "tool_use_id": "t1", "content": "x"},
        {"type": "tool_result", "tool_use_id": "t1", "content": "y"},
    ]
    with pytest.raises(ConversationError, match="do not match"):
        c.validate()


def test_tool_result_edge_cases():
    c = Conversation()
    c.queue_text("go")
    c.flush()
    c.add_assistant([tool_use("t1")])
    c.add_tool_result(None, "Posted.")  # a text-only submit has no tool_use id: does nothing
    c.add_tool_result("unknown", "x")  # MockBrain ids were never issued through add_assistant
    c.add_tool_result("t1", "")  # empty content is not allowed by the API: becomes 'ok'
    c.add_tool_result("t1", "again")  # answered once already: ignored
    c.flush()
    c.validate()
    assert c.messages[-1]["content"] == [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]


def test_add_assistant_twice_is_an_error_and_truncated_reply_can_be_dropped():
    c = Conversation()
    c.queue_text("go")
    c.flush()
    c.add_assistant([{"type": "text", "text": "cut o"}, tool_use("t1")])
    with pytest.raises(ConversationError):
        c.add_assistant([{"type": "text", "text": "x"}])
    c.drop_last_assistant()
    assert c.open_tool_ids == [] and c.messages[-1]["role"] == "user"
    c.queue_text("Your reply was cut off. Be briefer.")
    c.flush()
    c.validate()
    assert len(c.messages) == 1


def test_add_assistant_accepts_sdk_like_objects():
    class Block:
        def model_dump(self, exclude_none=True):
            return {"type": "tool_use", "id": "t9", "name": "get_price", "input": {"asset": "BTC"}}

    c = Conversation()
    c.queue_text("go")
    c.flush()
    c.add_assistant([Block()])
    assert c.open_tool_ids == ["t9"]


def test_render_turn():
    t = Trace(start=False)
    r = t.new("Bob", "@agent and the same for SOL")
    assert render_turn(r, r.turns[0]) == "[New request R1, message 1, from Bob] @agent and the same for SOL"
    t.amend(r.id, "Carol", "include ETH too")
    r = t.state.requests[r.id]
    assert render_turn(r, r.turns[1]) == "[R1, message 2, from Carol] include ETH too"
    low = r.model_copy(update={"low_confidence": True, "default_reading": "treated as a follow-up to R1"})
    assert render_turn(low, low.turns[0]).endswith(" (The router was unsure; treated as a follow-up to R1.)")


def test_seeding_from_the_board():
    t = Trace(start=False)
    r1 = t.new("Bob", "@agent ETH price?").id
    t.reply(r1, text="Bob: ETH is 3000")
    r2 = t.create(t.msg("Bob", "same for SOL"), depends_on=r1).id
    t.reply(r2, text="Bob: SOL is 150")
    t.amend(r2, "Bob", "in EUR please")  # after the answer: not yet folded by anyone
    r3 = t.create(t.msg("Bob", "and AVAX"), depends_on=r2).id  # no answer yet
    r4 = t.create(t.msg("Bob", "and DOGE"), depends_on=r2).id
    t.cancel(r4, "Bob")
    t.cancel(r1, "Bob")
    t.new("Zed", "@agent other thread")

    c = Conversation.seeded(t.state, r1)
    assert c.applied == {r1: 1, r2: 3, r3: 0, r4: 0}  # emitted, or 0
    assert c.noted_ended == [r1, r4]
    texts = [(m["role"], [b["text"] for b in m["content"]]) for m in c.messages]
    assert texts == [
        ("user", ["[New request R1, message 1, from Bob] @agent ETH price?"]),
        ("assistant", ["Bob: ETH is 3000"]),
        ("user", ["[R1 was cancelled]", "[New request R2, message 3, from Bob] same for SOL"]),  # merged
        ("assistant", ["Bob: SOL is 150"]),
        ("user", ["[New request R4, message 7, from Bob] and DOGE", "[R4 was cancelled]"]),
    ]
    # The seeded conversation is valid once the next request is folded in.
    c.queue_text("[New request R3, message 6, from Bob] and AVAX")
    c.flush()
    c.validate()
    assert "other thread" not in str(c.messages)


def test_seeding_notes_a_failed_request():
    t = Trace(start=False)
    r1 = t.new().id
    t.reply(r1)
    t.amend(r1)
    t.fail(r1)
    c = Conversation.seeded(t.state, r1)
    assert c.messages[-1]["content"][-1]["text"] == "[R1 failed]"
    assert c.applied == {r1: 1}
