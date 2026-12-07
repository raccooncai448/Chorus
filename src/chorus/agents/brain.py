"""Brain protocol, action types and the Conversation (spec 5.3).

The harness (agents/harness.py) drives a Brain. Two brains implement the
protocol: MockBrain (scripted) and LLMBrain (Claude). The Conversation is the
agent's context in Anthropic message-dict format:

    {"role": "user" | "assistant", "content": [block, ...]}
    block = {"type": "text", "text": str}
          | {"type": "tool_use", "id": str, "name": str, "input": dict}
          | {"type": "tool_result", "tool_use_id": str, "content": str, "is_error": bool}

The harness never appends user messages directly. It queues text
(`queue_text`) and tool results (`add_tool_result`); `flush()` builds the next
user message with tool results first, then text, which is what the Messages
API requires. LLMBrain calls `flush()` then `validate()` before every model
call, then `add_assistant(blocks)` with the response.
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from chorus.state import ChatState, Request, Turn


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolCalls:
    calls: list[ToolCall]


@dataclass
class Submit:
    request_label: str
    text: str
    tool_use_id: str | None = None


@dataclass
class Abandon:
    reason: str


Action = ToolCalls | Submit | Abandon


@dataclass
class ToolResult:
    """What a tool run returns to the harness. `text` goes back to the model."""

    text: str
    is_error: bool = False


class ToolRunner(Protocol):
    """Injected into the engine. The harness dispatches `noop` itself and calls
    this for every other tool name. A runner may take a fourth positional argument, `ctx`
    (agents.tools.ToolContext: the chat's state and toolbox, the request, the Anthropic client,
    the model permits and an emit hook); a three-argument runner is called without it."""

    async def __call__(self, name: str, args: dict[str, Any], settings: Any) -> ToolResult: ...


def accepts_ctx(runner: Any) -> bool:
    """True if `runner` can be called as runner(name, args, settings, ctx)."""
    try:
        params = list(inspect.signature(runner).parameters.values())
    except (TypeError, ValueError):
        return False
    if any(p.kind is p.VAR_POSITIONAL for p in params):
        return True
    positional = [p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
    return len(positional) >= 4


async def call_runner(runner: Any, name: str, args: dict[str, Any], settings: Any, ctx: Any) -> ToolResult:
    if accepts_ctx(runner):
        return await runner(name, args, settings, ctx)  # type: ignore[no-any-return]
    return await runner(name, args, settings)  # type: ignore[no-any-return]


class ConversationError(AssertionError):
    """Raised by Conversation.validate() when the message list would be rejected by the API."""


def render_turn(req: Request, turn: Turn) -> str:
    """One bracketed line per turn, as the agent sees it (spec 5.3, fold)."""
    if turn.kind == "create":
        line = f"[New request {req.label}, message {turn.seq}, from {turn.sender}] {turn.text}"
        if req.low_confidence:
            line += f" (The router was unsure; {req.default_reading or 'took a default reading'}.)"
        return line
    return f"[{req.label}, message {turn.seq}, from {turn.sender}] {turn.text}"


def ended_note(req: Request) -> str:
    return f"[{req.label} was cancelled]" if req.status == "cancelled" else f"[{req.label} failed]"


class Conversation:
    """One per agent, shared by all requests in its thread."""

    def __init__(self) -> None:
        self.current_label: str | None = None  # the request the harness is working on
        self.current_request_id: str | None = None
        self.stamp: int = 0  # applied version of the current request
        self.applied: dict[str, int] = {}  # request_id -> version folded in
        self.fold_count: dict[str, int] = {}  # request_id -> number of folds that added turns
        self.was_answered: dict[str, bool] = {}  # request_id -> had a posted answer when work_on began
        self.messages: list[dict[str, Any]] = []
        self.input_tokens: int = 0  # set by the brain; the harness copies it to AgentInfo
        self.noted_ended: list[str] = []  # request ids whose cancel/failure note was already queued
        self._pending_results: list[dict[str, Any]] = []
        self._pending_text: list[str] = []
        self._open_tools: list[str] = []  # tool_use ids of the last assistant message with no result yet

    # ---- writing ----

    def queue_text(self, text: str) -> None:
        """Goes into the next user message, after any tool results."""
        self._pending_text.append(text)

    def add_assistant(self, blocks: list[Any]) -> None:
        """Append the model's response. Accepts dicts or SDK content-block objects."""
        content = [_as_block(b) for b in blocks]
        if self.messages and self.messages[-1]["role"] == "assistant":
            raise ConversationError("two assistant messages in a row; call flush() before the model call")
        self.messages.append({"role": "assistant", "content": content})
        self._open_tools = [b["id"] for b in content if b.get("type") == "tool_use"]

    def add_tool_result(self, tool_use_id: str | None, content: str, is_error: bool = False) -> None:
        """Answer one tool_use. Does nothing for None (MockBrain, text-only submits) or for an id
        that is not open (already answered, or never issued through add_assistant)."""
        if tool_use_id is None or tool_use_id not in self._open_tools:
            return
        self._open_tools.remove(tool_use_id)
        block: dict[str, Any] = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content or "ok"}
        if is_error:
            block["is_error"] = True
        self._pending_results.append(block)

    def close_open_tools(self, reason: str) -> None:
        """An error result for every unanswered tool_use."""
        for tid in list(self._open_tools):
            self.add_tool_result(tid, reason, True)

    def drop_last_assistant(self) -> None:
        """Remove the last assistant message (a truncated reply) and forget its tool calls."""
        if self.messages and self.messages[-1]["role"] == "assistant":
            self.messages.pop()
            self._open_tools = []

    @property
    def open_tool_ids(self) -> list[str]:
        return list(self._open_tools)

    @property
    def has_pending(self) -> bool:
        return bool(self._pending_results or self._pending_text)

    def flush(self) -> None:
        """Build the next user message: tool results first, then queued text. Adjacent user
        content is merged into one message."""
        if not self._pending_results and not self._pending_text:
            return
        results = self._pending_results
        texts: list[dict[str, Any]] = (
            [{"type": "text", "text": "\n".join(self._pending_text)}] if self._pending_text else []
        )
        self._pending_results, self._pending_text = [], []
        if self.messages and self.messages[-1]["role"] == "user":
            old = self.messages[-1]["content"]
            old_results = [b for b in old if b.get("type") == "tool_result"]
            old_rest = [b for b in old if b.get("type") != "tool_result"]
            self.messages[-1]["content"] = old_results + results + old_rest + texts
        else:
            self.messages.append({"role": "user", "content": results + texts})

    # ---- checking ----

    def validate(self) -> None:
        """Assert the API's structural rules. Call after flush(), before a model call."""
        msgs = self.messages
        if not msgs:
            raise ConversationError("empty conversation")
        if msgs[0]["role"] != "user":
            raise ConversationError("the first message must be a user message")
        if msgs[-1]["role"] != "user":
            raise ConversationError("the last message must be a user message before a model call")
        if self._open_tools:
            raise ConversationError(f"tool calls without results: {self._open_tools}")
        for i, m in enumerate(msgs):
            if i and m["role"] == msgs[i - 1]["role"]:
                raise ConversationError(f"messages {i - 1} and {i} have the same role {m['role']}")
            if not m["content"]:
                raise ConversationError(f"message {i} is empty")
            prev_ids: list[str] = []
            if i and msgs[i - 1]["role"] == "assistant":
                prev_ids = [b["id"] for b in msgs[i - 1]["content"] if b.get("type") == "tool_use"]
            if m["role"] == "user":
                seen_text = False
                got: list[str] = []
                for b in m["content"]:
                    if b.get("type") == "tool_result":
                        if seen_text:
                            raise ConversationError(f"message {i}: tool_result after text")
                        got.append(b["tool_use_id"])
                    else:
                        seen_text = True
                if sorted(got) != sorted(prev_ids):
                    raise ConversationError(
                        f"message {i}: tool results {got} do not match the tool calls {prev_ids}"
                    )
            else:
                if any(b.get("type") == "tool_result" for b in m["content"]):
                    raise ConversationError(f"message {i}: tool_result in an assistant message")

    # ---- seeding ----

    @classmethod
    def seeded(cls, state: ChatState, thread_id: str) -> Conversation:
        """A replacement agent's conversation, rebuilt from the board (spec 5.3, Seeding)."""
        convo = cls()
        for r in state.requests.values():
            if r.thread_id != thread_id:
                continue
            convo.applied[r.id] = r.emitted or 0
            ended = r.status != "active"
            if r.emitted is not None:
                lines = [render_turn(r, t) for t in r.turns if t.seq <= r.emitted]
                convo._append("user", "\n".join(lines))
                reply = state.messages.get(r.last_reply_seq) if r.last_reply_seq is not None else None
                convo._append("assistant", reply.text if reply is not None else "(answer posted)")
            elif ended:
                # Not answered, but ended: say what it was, so the note below has a referent.
                convo._append("user", "\n".join(render_turn(r, t) for t in r.turns))
            if ended:
                convo._append("user", ended_note(r))
                convo.noted_ended.append(r.id)
        return convo

    def _append(self, role: str, text: str) -> None:
        if not text:
            text = "(empty)"
        block = {"type": "text", "text": text}
        if self.messages and self.messages[-1]["role"] == role:
            self.messages[-1]["content"].append(block)
        else:
            self.messages.append({"role": role, "content": [block]})


def _as_block(b: Any) -> dict[str, Any]:
    if isinstance(b, dict):
        return b
    dump = getattr(b, "model_dump", None)
    if dump is not None:
        d = dump(exclude_none=True)
        if isinstance(d, dict):
            return d
    raise TypeError(f"not a content block: {b!r}")


@runtime_checkable
class Brain(Protocol):
    async def next_action(self, convo: Conversation) -> Action: ...
