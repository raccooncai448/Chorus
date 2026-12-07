"""LLMBrain against a stub client (spec 8.6). The harness-interaction cases drive the Conversation
the way work_on does in spec 5.3; every model call is checked to have followed flush() and validate()."""
from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest

from chorus.agents.brain import Abandon, Conversation, Submit, ToolCalls
from chorus.agents.llm_brain import CUT_OFF, SUBMIT_ALONE, SUBMIT_ONCE, LLMBrain, context_tokens, is_retryable
from chorus.agents.tools import TOOL_SCHEMAS

MODEL = "claude-sonnet-5-5"


def text(t: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=t)


def tool(id: str, name: str, **args: Any) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=id, name=name, input=args)


def submit(id: str, request: str, answer: str) -> SimpleNamespace:
    return tool(id, "submit_answer", request=request, text=answer)


def thinking(sig: str = "sig") -> SimpleNamespace:
    return SimpleNamespace(type="thinking", thinking="", signature=sig)


def reply(*blocks: Any, stop: str | None = None, tokens: int = 100, **usage: int) -> SimpleNamespace:
    if stop is None:
        stop = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
    return SimpleNamespace(content=list(blocks), stop_reason=stop, usage=SimpleNamespace(input_tokens=tokens, **usage))


class StubClient:
    """Returns canned responses in order (an exception instance is raised instead) and records
    a snapshot of every request. Before answering, it re-checks what the API would check."""

    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **params: Any) -> Any:
        self.requests.append(copy.deepcopy(params))
        check = Conversation()
        check.messages = copy.deepcopy(params["messages"])
        check.validate()  # the conversation was flushed and valid when it was sent
        assert self.responses, "the brain made more model calls than the test scripted"
        nxt = self.responses.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    def last_user(self, call: int = -1) -> list[dict[str, Any]]:
        msg = self.requests[call]["messages"][-1]
        assert msg["role"] == "user"
        return msg["content"]


def new_convo(label: str = "R1", line: str = "[New request R1, message 1, from Alice] @agent what's BTC at?") -> Conversation:
    """As the harness leaves it after work_on's first fold."""
    convo = Conversation()
    convo.current_label = label
    convo.current_request_id = "c1:1"
    convo.stamp = 1
    convo.queue_text(line)
    return convo


def results(content: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {b["tool_use_id"]: b for b in content if b["type"] == "tool_result"}


def texts(content: list[dict[str, Any]]) -> list[str]:
    return [b["text"] for b in content if b["type"] == "text"]


def ready(convo: Conversation) -> None:
    """What the brain does before the next call: it must succeed after every harness path."""
    convo.flush()
    convo.validate()


# ---- the response -> Action table (spec 6.2) ----


async def test_request_shape_follows_the_current_api() -> None:
    client = StubClient(reply(submit("t1", "R1", "Alice, BTC is at $98,672.")))
    await LLMBrain(client, MODEL).next_action(new_convo())
    req = client.requests[0]
    assert req["model"] == MODEL and req["tools"] == TOOL_SCHEMAS
    assert "temperature" not in req and "top_p" not in req  # rejected by the current models
    assert "tool_choice" not in req  # a forced tool call is a 400 on the agent model
    assert "thinking" not in req and req["output_config"] == {"effort": "low"}
    assert req["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert req["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "[New request R1, message 1, from Alice] @agent what's BTC at?"}]}
    ]


async def test_tool_calls_without_submit() -> None:
    client = StubClient(reply(thinking(), tool("t1", "get_price", asset="BTC"), tool("t2", "get_price", asset="ETH")))
    convo = new_convo()
    action = await LLMBrain(client, MODEL).next_action(convo)
    assert isinstance(action, ToolCalls)
    assert [(c.id, c.name, c.args) for c in action.calls] == [("t1", "get_price", {"asset": "BTC"}), ("t2", "get_price", {"asset": "ETH"})]
    # thinking blocks go back exactly as they came, empty text included
    assert convo.messages[-1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig"}
    for c in action.calls:
        convo.add_tool_result(c.id, '{"price_usd":1}')
    ready(convo)


async def test_single_submit() -> None:
    client = StubClient(reply(submit("t1", "R1", "Alice, BTC is at $98,672.")))
    convo = new_convo()
    action = await LLMBrain(client, MODEL).next_action(convo)
    assert action == Submit("R1", "Alice, BTC is at $98,672.", "t1")
    convo.add_tool_result(action.tool_use_id, "Posted.")
    convo.queue_text("[New request R2, message 3, from Alice] and ETH?")
    ready(convo)


async def test_text_only_twice_becomes_a_submit() -> None:
    client = StubClient(reply(text("BTC is around $98k.")), reply(text("Alice, BTC is at $98,672.")))
    convo = new_convo()
    brain = LLMBrain(client, MODEL)
    action = await brain.next_action(convo)
    assert action == Submit("R1", "Alice, BTC is at $98,672.", None)
    assert len(client.requests) == 2
    # the first text was kept, then the nudge was sent as the next user message
    second = client.requests[1]["messages"]
    assert second[-2] == {"role": "assistant", "content": [{"type": "text", "text": "BTC is around $98k."}]}
    assert texts(client.last_user()) == ["Call submit_answer to finish R1."]
    # harness: a submit with no tool_use id adds nothing; the next fold must still produce a valid call
    convo.add_tool_result(action.tool_use_id, "Posted.")
    convo.queue_text("[R1, message 4, from Alice] in EUR please")
    ready(convo)
    assert convo.messages[-1]["role"] == "user" and convo.messages[-2]["role"] == "assistant"


async def test_text_only_once_then_a_tool_call_resets_the_nudge() -> None:
    client = StubClient(
        reply(text("Let me check.")),
        reply(tool("t1", "get_price", asset="BTC")),
        reply(text("It is $98,672.")),
        reply(submit("t2", "R1", "Alice, BTC is at $98,672.")),
    )
    convo = new_convo()
    brain = LLMBrain(client, MODEL)
    first = await brain.next_action(convo)
    assert isinstance(first, ToolCalls)
    convo.add_tool_result("t1", '{"price_usd":98672.7}')
    # text-only again later is a first time again: nudged, not submitted
    assert await brain.next_action(convo) == Submit("R1", "Alice, BTC is at $98,672.", "t2")
    assert len(client.requests) == 4


async def test_get_price_together_with_submit() -> None:
    client = StubClient(
        reply(tool("t1", "get_price", asset="BTC"), submit("t2", "R1", "Alice, BTC is at ...")),
        reply(submit("t3", "R1", "Alice, BTC is at $98,672.")),
    )
    convo = new_convo()
    brain = LLMBrain(client, MODEL)
    action = await brain.next_action(convo)
    assert isinstance(action, ToolCalls) and [c.name for c in action.calls] == ["get_price"]
    convo.add_tool_result("t1", '{"price_usd":98672.7}')  # harness: results of the tools it ran
    ready(convo)
    assert await brain.next_action(convo) == Submit("R1", "Alice, BTC is at $98,672.", "t3")
    got = results(client.last_user())
    assert set(got) == {"t1", "t2"}
    assert got["t2"]["content"] == SUBMIT_ALONE and got["t2"]["is_error"] is True
    assert "is_error" not in got["t1"]


async def test_wrong_label() -> None:
    client = StubClient(reply(submit("t1", "R7", "Alice, BTC is at $98,672.")), reply(submit("t2", "R1", "Alice, BTC is at $98,672.")))
    convo = new_convo()
    brain = LLMBrain(client, MODEL)
    action = await brain.next_action(convo)
    assert action == Submit("R7", "Alice, BTC is at $98,672.", "t1")  # the brain reports; the harness judges
    assert action.request_label != convo.current_label
    convo.add_tool_result(action.tool_use_id, "You are working on R1. Submit that request.", True)
    ready(convo)
    assert await brain.next_action(convo) == Submit("R1", "Alice, BTC is at $98,672.", "t2")
    assert results(client.last_user())["t1"]["is_error"] is True


async def test_two_submits() -> None:
    client = StubClient(reply(submit("t1", "R1", "first"), submit("t2", "R1", "second")), reply(text("ok")), reply(text("ok")))
    convo = new_convo()
    brain = LLMBrain(client, MODEL)
    action = await brain.next_action(convo)
    assert action == Submit("R1", "first", "t1")
    convo.add_tool_result(action.tool_use_id, "Posted.")
    convo.queue_text("[R1, message 5, from Alice] actually in EUR")
    ready(convo)
    await brain.next_action(convo)
    got = results(client.requests[1]["messages"][-1]["content"])
    assert got["t1"]["content"] == "Posted." and got["t2"]["content"] == SUBMIT_ONCE and got["t2"]["is_error"] is True


async def test_two_submits_with_another_tool() -> None:
    client = StubClient(reply(submit("t1", "R1", "a"), tool("t2", "get_price", asset="SOL"), submit("t3", "R1", "b")))
    convo = new_convo()
    action = await LLMBrain(client, MODEL).next_action(convo)
    assert isinstance(action, ToolCalls) and [c.id for c in action.calls] == ["t2"]
    convo.add_tool_result("t2", "{}")
    ready(convo)
    got = results(convo.messages[-1]["content"])
    assert got["t1"]["content"] == got["t3"]["content"] == SUBMIT_ALONE


async def test_cut_off_reply_is_dropped_and_retried_once() -> None:
    client = StubClient(
        reply(text("Alice, here is a very long"), stop="max_tokens"),
        reply(submit("t1", "R1", "Alice, BTC is at $98,672.")),
    )
    convo = new_convo()
    action = await LLMBrain(client, MODEL).next_action(convo)
    assert action == Submit("R1", "Alice, BTC is at $98,672.", "t1")
    retry = client.requests[1]["messages"]
    assert [m["role"] for m in retry] == ["user"]  # the truncated assistant message never entered the history
    assert texts(retry[0]["content"])[-1].endswith(CUT_OFF)
    assert all("very long" not in str(m) for m in convo.messages)
    convo.add_tool_result("t1", "Posted.")
    convo.queue_text("[New request R2, message 3, from Alice] and ETH?")
    ready(convo)


async def test_cut_off_twice_abandons() -> None:
    cut = reply(tool("t1", "get_price", asset="BTC"), stop="max_tokens")
    client = StubClient(cut, copy.deepcopy(cut))
    convo = new_convo()
    assert await LLMBrain(client, MODEL).next_action(convo) == Abandon("response too long")
    assert convo.open_tool_ids == []  # a cut-off tool call leaves nothing dangling
    convo.close_open_tools("Abandoned.")
    convo.queue_text("[New request R2, message 3, from Alice] and ETH?")
    ready(convo)


@pytest.mark.parametrize("stop", ["refusal", "pause_turn", "model_context_window_exceeded", "something_new"])
async def test_other_stop_reasons_abandon(stop: str) -> None:
    client = StubClient(reply(stop=stop))
    convo = new_convo()
    assert await LLMBrain(client, MODEL).next_action(convo) == Abandon(stop)
    assert all(m["role"] == "user" for m in convo.messages)  # a refused reply is not replayed
    convo.queue_text("[New request R2, message 3, from Alice] and ETH?")
    ready(convo)


async def test_malformed_submit_gets_an_error_and_another_try() -> None:
    client = StubClient(reply(tool("t1", "submit_answer", request="R1")), reply(submit("t2", "R1", "Alice, done.")))
    convo = new_convo()
    assert await LLMBrain(client, MODEL).next_action(convo) == Submit("R1", "Alice, done.", "t2")
    assert results(client.last_user())["t1"]["is_error"] is True


async def test_gives_up_when_the_model_never_produces_an_action() -> None:
    bad = reply(tool("t1", "submit_answer", request="R1"))
    client = StubClient(*[copy.deepcopy(bad) for _ in range(4)])
    action = await LLMBrain(client, MODEL).next_action(new_convo())
    assert isinstance(action, Abandon) and len(client.requests) == 4


async def test_empty_text_twice_abandons_without_corrupting_history() -> None:
    client = StubClient(reply(thinking()), reply(text("  ")))
    convo = new_convo()
    assert await LLMBrain(client, MODEL).next_action(convo) == Abandon("no answer produced")
    assert [m["role"] for m in convo.messages] == ["user"]


# ---- harness interaction (spec 5.3, the step boundary) ----


async def test_stale_refusal_then_resubmit() -> None:
    client = StubClient(
        reply(submit("t1", "R1", "Alice, BTC funding averaged 0.0012%/h this week.")),
        reply(tool("t2", "get_funding_rates", asset="ETH", days=7, granularity="daily")),
        reply(submit("t3", "R1", "Alice, BTC averaged 0.0012%/h and ETH 0.0010%/h this week (ETH added as Carol asked).")),
    )
    convo = new_convo(line="[New request R1, message 1, from Alice] @agent BTC funding this week")
    brain = LLMBrain(client, MODEL)
    first = await brain.next_action(convo)
    assert isinstance(first, Submit) and first.tool_use_id == "t1"
    # harness: the gate said 'stale', then fold() queued the turn the agent had not seen
    convo.add_tool_result(first.tool_use_id, "Not posted: the request changed. Revise and submit again.", True)
    convo.queue_text("[R1, message 8, from Carol] include ETH too")
    convo.stamp = 8
    ready(convo)

    second = await brain.next_action(convo)
    assert isinstance(second, ToolCalls)
    sent = client.last_user()
    assert [b["type"] for b in sent] == ["tool_result", "text"]  # the refusal first, then the update
    assert sent[0]["is_error"] is True and sent[1]["text"] == "[R1, message 8, from Carol] include ETH too"
    convo.add_tool_result("t2", '{"mean":0.001}')
    ready(convo)

    third = await brain.next_action(convo)
    assert isinstance(third, Submit) and third.tool_use_id == "t3" and "Carol" in third.text
    convo.add_tool_result(third.tool_use_id, "Posted.")
    assert convo.open_tool_ids == []


async def test_cancel_while_tool_calls_pending() -> None:
    client = StubClient(
        reply(tool("t1", "get_funding_rates", asset="DOGE", days=90, granularity="daily"), tool("t2", "get_price", asset="DOGE")),
        reply(submit("t3", "R2", "Alice, ETH is at $3,412.")),
    )
    convo = new_convo(line="[New request R1, message 1, from Alice] @agent 90 day DOGE funding history")
    brain = LLMBrain(client, MODEL)
    action = await brain.next_action(convo)
    assert isinstance(action, ToolCalls) and len(action.calls) == 2
    # harness step boundary: the request was cancelled while the model was thinking, so the tools never run
    convo.queue_text("[R1 was cancelled]")
    convo.close_open_tools("Interrupted: this request ended.")
    ready(convo)
    closed = results(convo.messages[-1]["content"])
    assert set(closed) == {"t1", "t2"} and all(r["is_error"] for r in closed.values())

    # the same agent later picks up a follow-up in its thread
    convo.current_label = "R2"
    convo.queue_text("[New request R2, message 5, from Alice] @agent ETH price instead")
    assert await brain.next_action(convo) == Submit("R2", "Alice, ETH is at $3,412.", "t3")
    sent = client.last_user()
    kinds = [b["type"] for b in sent]
    assert kinds[:2] == ["tool_result", "tool_result"] and set(kinds[2:]) == {"text"}  # results before any text
    told = "\n".join(texts(sent))
    assert told.index("[R1 was cancelled]") < told.index("New request R2")


async def test_update_arriving_while_tool_calls_pending() -> None:
    client = StubClient(
        reply(tool("t1", "get_funding_rates", asset="BTC", days=7, granularity="daily")),
        reply(tool("t2", "get_funding_rates", asset="BTC", days=30, granularity="daily")),
        reply(submit("t3", "R1", "Alice, BTC funding averaged 0.0012%/h over the last 30 days.")),
    )
    convo = new_convo(line="[New request R1, message 1, from Alice] @agent BTC funding this week")
    brain = LLMBrain(client, MODEL)
    first = await brain.next_action(convo)
    assert isinstance(first, ToolCalls)
    # harness step boundary: version moved, so fold() queues the update; the tool calls still run
    convo.queue_text("[R1, message 5, from Alice] actually make it the last 30 days")
    convo.stamp = 5
    convo.add_tool_result("t1", '{"mean":0.0012,"days":7}')
    ready(convo)

    second = await brain.next_action(convo)
    sent = client.last_user()
    assert [b["type"] for b in sent] == ["tool_result", "text"]  # the update text follows the results
    assert sent[0]["tool_use_id"] == "t1" and "last 30 days" in sent[1]["text"]
    assert isinstance(second, ToolCalls) and second.calls[0].args["days"] == 30
    convo.add_tool_result("t2", '{"mean":0.0012,"days":30}')
    ready(convo)
    third = await brain.next_action(convo)
    assert isinstance(third, Submit) and third.request_label == "R1"


async def test_submit_made_stale_at_the_step_boundary_is_not_posted() -> None:
    client = StubClient(reply(submit("t1", "R1", "old draft")), reply(submit("t2", "R1", "new draft")))
    convo = new_convo()
    brain = LLMBrain(client, MODEL)
    assert isinstance(await brain.next_action(convo), Submit)
    convo.close_open_tools("Not posted: the request changed.")  # harness: the draft is already stale
    convo.queue_text("[R1, message 4, from Alice] in EUR please")
    ready(convo)
    assert await brain.next_action(convo) == Submit("R1", "new draft", "t2")


# ---- usage and errors ----


async def test_records_context_size_including_cached_tokens() -> None:
    client = StubClient(
        reply(tool("t1", "get_price", asset="BTC"), tokens=1200),
        reply(submit("t2", "R1", "x"), tokens=40, cache_read_input_tokens=1100, cache_creation_input_tokens=160),
    )
    convo = new_convo()
    brain = LLMBrain(client, MODEL)
    await brain.next_action(convo)
    assert convo.input_tokens == 1200
    convo.add_tool_result("t1", "{}")
    await brain.next_action(convo)
    assert convo.input_tokens == 1300
    assert context_tokens(SimpleNamespace(input_tokens=5, cache_read_input_tokens=None)) == 5


def _status_error(cls: type[anthropic.APIStatusError], status: int) -> anthropic.APIStatusError:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls("boom", response=httpx2.Response(status, request=request), body=None)


def _connection_error() -> anthropic.APIConnectionError:
    return anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))


def test_which_errors_are_retried() -> None:
    assert is_retryable(_status_error(anthropic.RateLimitError, 429))
    assert is_retryable(_status_error(anthropic.InternalServerError, 500))
    assert is_retryable(_status_error(anthropic.APIStatusError, 529))
    assert is_retryable(_connection_error())
    assert is_retryable(anthropic.APITimeoutError(request=httpx2.Request("POST", "https://x")))
    assert not is_retryable(_status_error(anthropic.BadRequestError, 400))
    assert not is_retryable(_status_error(anthropic.AuthenticationError, 401))
    assert not is_retryable(ValueError("bug"))


async def test_backoff_then_success() -> None:
    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)

    client = StubClient(
        _status_error(anthropic.RateLimitError, 429),
        _connection_error(),
        _status_error(anthropic.InternalServerError, 503),
        reply(submit("t1", "R1", "ok")),
    )
    action = await LLMBrain(client, MODEL, sleep=fake_sleep).next_action(new_convo())
    assert action == Submit("R1", "ok", "t1") and slept == [1.0, 2.0, 4.0]
    assert all(r["messages"] == client.requests[0]["messages"] for r in client.requests)  # retries resend the same history


async def test_error_that_survives_the_backoff_propagates() -> None:
    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)

    client = StubClient(*[_status_error(anthropic.RateLimitError, 429) for _ in range(5)])
    convo = new_convo()
    with pytest.raises(anthropic.RateLimitError):
        await LLMBrain(client, MODEL, sleep=fake_sleep).next_action(convo)
    assert slept == [1.0, 2.0, 4.0, 8.0] and len(client.requests) == 5
    ready(convo)  # the conversation is still sendable by a later call


async def test_non_retryable_error_propagates_at_once() -> None:
    client = StubClient(_status_error(anthropic.BadRequestError, 400))
    with pytest.raises(anthropic.BadRequestError):
        await LLMBrain(client, MODEL, sleep=None).next_action(new_convo())  # type: ignore[arg-type]
    assert len(client.requests) == 1


def test_sdk_retries_are_set_on_a_real_client() -> None:
    brain = LLMBrain(anthropic.AsyncAnthropic(api_key="test-key-not-real"), MODEL)
    assert brain.client.max_retries == 4


# ---- the tool list is built per call from the chat's toolbox ----


async def test_a_tool_created_by_one_agent_is_offered_to_another_on_its_next_call() -> None:
    from chorus.agents.toolbox import Toolbox
    from chorus.agents.tools import tool_schemas
    from chorus.live import make_brain

    box = Toolbox()  # one per chat, shared by its agents
    settings = SimpleNamespace(AGENT_MODEL=MODEL)
    client_a = StubClient(reply(tool("a1", "list_tools")), reply(submit("a2", "R1", "Alice, done.")))
    client_b = StubClient(reply(tool("b1", "list_tools")), reply(tool("b2", "price_stats", symbol="ETH")))
    brain_a, brain_b = make_brain(settings, client_a, toolbox=box), make_brain(settings, client_b, toolbox=box)
    convo_a, convo_b = new_convo(), new_convo(label="R2", line="[New request R2, message 2, from Bob] @agent ETH?")

    await brain_a.next_action(convo_a)
    await brain_b.next_action(convo_b)
    assert client_a.requests[0]["tools"] == TOOL_SCHEMAS == client_b.requests[0]["tools"]  # a blank toolbox

    code = "def run(args):\n    return 1\n"
    box.create("price_stats", "Stats.", {"type": "object", "properties": {"symbol": {"type": "string"}}}, code, "R1")
    convo_a.add_tool_result("a1", "ok")
    convo_b.add_tool_result("b1", "ok")
    await brain_a.next_action(convo_a)
    action = await brain_b.next_action(convo_b)
    for client in (client_a, client_b):
        offered = client.requests[1]["tools"]
        assert offered == tool_schemas(box) and offered[: len(TOOL_SCHEMAS)] == TOOL_SCHEMAS  # built-ins stay a stable prefix
        assert offered[-1] == {
            "name": "price_stats", "description": "Stats.",
            "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": []},
        }
    assert isinstance(action, ToolCalls) and action.calls[0].name == "price_stats"  # B uses A's tool


async def test_a_fixed_tool_list_is_still_accepted() -> None:
    fixed = [TOOL_SCHEMAS[-1]]
    client = StubClient(reply(submit("t1", "R1", "Alice, hi.")))
    await LLMBrain(client, MODEL, tools=fixed).next_action(new_convo())
    assert client.requests[0]["tools"] == fixed
