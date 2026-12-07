"""LLMClassifier against a stub client (spec 8.6): a valid result, and the three failures that
must end in the router's non-destructive default."""
from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from typing import Any

import anthropic
import pytest

from chorus.config import sim_settings
from chorus.ingest import mentions_assistant
from chorus.router.classifier import Decision, Kind, default_decision, validate
from chorus.router.llm_classifier import ClassifierError, LLMClassifier, parse_decision
from chorus.router.prompts import CLASSIFY_TOOL, SYSTEM_PROMPT, render_user_content
from chorus.state import ChatState, Message, Request, Turn

MODEL = "claude-haiku-5-5"
SETTINGS = sim_settings()


def classify_reply(stop: str = "tool_use", **data: Any) -> SimpleNamespace:
    block = SimpleNamespace(type="tool_use", id="t1", name="classify", input=data)
    return SimpleNamespace(content=[block], stop_reason=stop, usage=SimpleNamespace(input_tokens=900))


class StubClient:
    def __init__(self, response: Any = None, delay: float = 0.0) -> None:
        self.response = response
        self.delay = delay
        self.requests: list[dict[str, Any]] = []
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **params: Any) -> Any:
        self.requests.append(copy.deepcopy(params))
        if self.delay:
            await asyncio.sleep(self.delay)
        if isinstance(self.response, BaseException):
            raise self.response
        return self.response


def request(label: str, seq: int, requester: str, text: str, *, updated_t: float = 95.0, answered: bool = False) -> Request:
    return Request(
        id=f"c1:{seq}",
        label=label,
        chat_id="c1",
        thread_id=f"c1:{seq}",
        origin_seq=seq,
        requester=requester,
        turns=[Turn(seq=seq, sender=requester, text=text, kind="create")],
        version=seq,
        emitted=seq if answered else None,
        last_reply_seq=seq + 1 if answered else None,
        phase="answered" if answered else "working",
        settled=answered,
        updated_t=updated_t,
    )


def message(seq: int, sender: str, text: str, reply_to: int | None = None) -> Message:
    return Message(chat_id="c1", seq=seq, sender=sender, text=text, reply_to=reply_to, mentions_agent=mentions_assistant(text), t=100.0)


@pytest.fixture
def chat() -> tuple[ChatState, list[Request], list[Message]]:
    r1 = request("R1", 1, "Alice", "@agent summarize this week's BTC funding rates")
    r2 = request("R2", 2, "Bob", "@agent what's ETH trading at?", answered=True)
    recent = [message(1, "Alice", r1.turns[0].text), message(2, "Bob", r2.turns[0].text)]
    recent.append(Message(chat_id="c1", seq=3, sender="agent", is_agent=True, text="Bob, ETH is at $3,412.", reply_to=2, request_id=r2.id, reply_kind="answer", version=2, t=98.0))
    state = ChatState(chat_id="c1", requests={r1.id: r1, r2.id: r2}, messages={m.seq: m for m in recent})
    return state, [r1, r2], recent


async def route(client: Any, msg: Message, state: ChatState, cands: list[Request], recent: list[Message], timeout: float = 5.0) -> Decision:
    """The router worker's path around the classifier (spec 5.2)."""
    state.messages[msg.seq] = msg
    classifier = LLMClassifier(client, MODEL)
    try:
        d = await asyncio.wait_for(classifier.classify(msg, cands, recent), timeout)
        d = validate(d, msg, cands, state, SETTINGS)
    except Exception as e:  # noqa: BLE001 - as the router does
        d = default_decision(msg, cands, None, repr(e), state)
    return d


# ---- a valid result ----


async def test_valid_result_maps_label_to_request_id(chat: tuple[ChatState, list[Request], list[Message]]) -> None:
    state, cands, recent = chat
    client = StubClient(classify_reply(kind="AMEND", target="R1", confidence=0.93, reason="Alice changes the window."))
    msg = message(4, "Alice", "actually make it the last 30 days")
    d = await route(client, msg, state, cands, recent)
    assert d == Decision(Kind.AMEND, "c1:1", 0.93, "Alice changes the window.", "model")

    req = client.requests[0]
    assert req["model"] == MODEL and req["max_tokens"] == 300
    assert req["tools"] == [CLASSIFY_TOOL]
    assert req["tool_choice"] == {"type": "tool", "name": "classify", "disable_parallel_tool_use": True}
    assert "temperature" not in req and "top_p" not in req and "top_k" not in req  # a 400 on the current models
    assert req["thinking"] == {"type": "disabled"} and req["output_config"] == {"effort": "low"}
    assert req["system"][0]["text"] == SYSTEM_PROMPT
    assert req["messages"] == [{"role": "user", "content": render_user_content(msg, cands, recent)}]


async def test_chatter_and_new_ignore_any_target(chat: tuple[ChatState, list[Request], list[Message]]) -> None:
    state, cands, recent = chat
    client = StubClient(classify_reply(kind="CHATTER", target=None, confidence=0.9, reason="Banter."))
    d = await route(client, message(4, "Alice", "lol Bob"), state, cands, recent)
    assert (d.kind, d.target, d.method) == (Kind.CHATTER, None, "model")
    stray = parse_decision(classify_reply(kind="NEW", target="R9", confidence=0.9, reason="x"), cands)
    assert (stray.kind, stray.target) == (Kind.NEW, None)


def test_sdk_retries_and_timeout_on_a_real_client() -> None:
    c = LLMClassifier(anthropic.AsyncAnthropic(api_key="test-key-not-real"), MODEL, timeout_s=8)
    assert c.client.max_retries == 1 and c.client.timeout == 8


# ---- malformed tool input: raises, and the router falls to the default ----

MALFORMED = [
    pytest.param({"kind": "AMEND", "target": "R1", "confidence": "high", "reason": "x"}, id="confidence-not-a-number"),
    pytest.param({"kind": "AMEND", "target": "R1", "confidence": 1.7, "reason": "x"}, id="confidence-out-of-range"),
    pytest.param({"kind": "REPLACE", "target": "R1", "confidence": 0.9, "reason": "x"}, id="unknown-kind"),
    pytest.param({"target": "R1", "confidence": 0.9, "reason": "x"}, id="missing-kind"),
    pytest.param({"kind": "AMEND", "target": None, "confidence": 0.9, "reason": "x"}, id="amend-without-target"),
    pytest.param({"kind": "AMEND", "target": ["R1"], "confidence": 0.9, "reason": "x"}, id="target-not-a-string"),
    pytest.param({"kind": "AMEND", "target": "R1", "confidence": 0.9}, id="missing-reason"),
]


@pytest.mark.parametrize("data", MALFORMED)
async def test_malformed_tool_input_ends_in_the_default(chat: tuple[ChatState, list[Request], list[Message]], data: dict[str, Any]) -> None:
    state, cands, recent = chat
    with pytest.raises(ClassifierError):
        parse_decision(classify_reply(**data), cands)
    d = await route(StubClient(classify_reply(**data)), message(4, "Alice", "actually make it the last 30 days"), state, cands, recent)
    # Alice has exactly one open request: the default adds a follow-up to it and never amends it
    assert (d.kind, d.target, d.method, d.low_confidence) == (Kind.FOLLOW_UP, "c1:1", "default", True)
    assert d.default_reading == "treated as a follow-up to R1"
    assert "ClassifierError" in d.reason


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(SimpleNamespace(content=[SimpleNamespace(type="text", text="AMEND R1")], stop_reason="end_turn", usage=None), id="no-tool-call"),
        pytest.param(SimpleNamespace(content=[], stop_reason="refusal", usage=None), id="refusal"),
        pytest.param(classify_reply(stop="max_tokens", kind="AMEND"), id="cut-off"),
        pytest.param(SimpleNamespace(content=[SimpleNamespace(type="tool_use", id="t", name="classify", input="AMEND")], stop_reason="tool_use", usage=None), id="input-not-an-object"),
    ],
)
async def test_missing_or_unusable_tool_call_ends_in_the_default(chat: tuple[ChatState, list[Request], list[Message]], response: Any) -> None:
    state, cands, recent = chat
    with pytest.raises(ClassifierError):
        parse_decision(response, cands)
    d = await route(StubClient(response), message(4, "Carol", "@agent include ETH too"), state, cands, recent)
    assert (d.kind, d.target, d.method, d.default_reading) == (Kind.NEW, None, "default", "treated as a new request")


# ---- unknown label ----


async def test_unknown_label_ends_in_the_default(chat: tuple[ChatState, list[Request], list[Message]]) -> None:
    state, cands, recent = chat
    reply = classify_reply(kind="CANCEL", target="R7", confidence=0.95, reason="Withdraws it.")
    with pytest.raises(ClassifierError, match="unknown request label 'R7'"):
        parse_decision(reply, cands)
    # a reply to R1's message: the default follows up on what was replied to, and cancels nothing
    d = await route(StubClient(reply), message(4, "Carol", "never mind this one", reply_to=1), state, cands, recent)
    assert (d.kind, d.target, d.method) == (Kind.FOLLOW_UP, "c1:1", "default")
    assert state.requests["c1:1"].status == "active"


# ---- timeout and API errors ----


async def test_timeout_ends_in_the_default(chat: tuple[ChatState, list[Request], list[Message]]) -> None:
    state, cands, recent = chat
    client = StubClient(classify_reply(kind="AMEND", target="R1", confidence=0.99, reason="late"), delay=30.0)
    d = await route(client, message(4, "Dave", "30 days would be better"), state, cands, recent, timeout=0.01)
    # Dave has no request, no reply-to and no @agent: the default is to do nothing
    assert (d.kind, d.target, d.method) == (Kind.CHATTER, None, "default")
    assert "TimeoutError" in d.reason and len(client.requests) == 1


async def test_api_error_ends_in_the_default(chat: tuple[ChatState, list[Request], list[Message]]) -> None:
    state, cands, recent = chat
    d = await route(StubClient(RuntimeError("connection reset")), message(4, "Alice", "make it hourly"), state, cands, recent)
    assert (d.kind, d.target, d.method) == (Kind.FOLLOW_UP, "c1:1", "default")


async def test_low_confidence_amend_is_downgraded_by_validation(chat: tuple[ChatState, list[Request], list[Message]]) -> None:
    state, cands, recent = chat
    client = StubClient(classify_reply(kind="AMEND", target="R2", confidence=0.4, reason="Could be either."))
    d = await route(client, message(4, "Bob", "also SOL"), state, cands, recent)
    assert (d.kind, d.target, d.method, d.low_confidence) == (Kind.FOLLOW_UP, "c1:2", "default", True)


# ---- the user-content renderer (spec 6.1) ----


def test_render_user_content(chat: tuple[ChatState, list[Request], list[Message]]) -> None:
    _, cands, recent = chat
    cands[0].turns.append(Turn(seq=4, sender="Alice", text="x" * 500, kind="amend"))
    older = [message(-i, "Dave", f"old {i}") for i in range(5, 0, -1)]
    msg = message(6, "Carol", "include ETH too", reply_to=1)
    out = render_user_content(msg, cands, [*older, *recent])
    assert "R1 | requester: Alice | phase: working | last activity: 5 s ago" in out
    assert "R2 | requester: Bob | phase: answered" in out
    assert "x" * 199 + "…" in out and "x" * 200 not in out  # turns are cut to 200 characters
    assert out.count("\n[") == 6 and "old 5" not in out and "old 4" not in out  # only the last six messages
    assert "[3] Chorus (answer for R2): Bob, ETH is at $3,412." in out
    assert "seq: 6\nsender: Carol\nmentions @Chorus: no\nreply-to: message 1, which belongs to R1" in out
    assert "text: include ETH too" in out

    plain = render_user_content(message(7, "Bob", "@agent and SOL?"), [], [])
    assert "(none: the assistant has no open or recent requests)" in plain
    assert "mentions @Chorus: yes\nreply-to: none" in plain

    to_answer = render_user_content(message(8, "Dave", "what about SOL?", reply_to=3), cands, recent)
    assert "reply-to: message 3, which belongs to R2" in to_answer  # a reply to the agent's answer resolves too


def test_system_prompt_covers_the_spec() -> None:
    for kind in Kind:
        assert kind.value in SYSTEM_PROMPT
    assert SYSTEM_PROMPT.count("<example>") == 6
    assert "choose FOLLOW_UP and lower your confidence" in " ".join(SYSTEM_PROMPT.split())
    assert CLASSIFY_TOOL["input_schema"]["required"] == ["kind", "target", "confidence", "reason"]
