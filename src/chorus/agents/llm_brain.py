"""LLMBrain (spec 6.2): a tool-use loop over the Messages API, one model call per action.

Checked against the current API (NOTES-live.md). The points that shape this file:

- The agent model rejects a forced `tool_choice`, so the loop runs with `auto` (the default)
  and nudges the model when it ends a turn without calling submit_answer.
- Sampling parameters are gone; `output_config.effort` is the only depth control.
- Thinking is on by default, counts toward `max_tokens` and comes back as `thinking` blocks
  that must be returned unchanged, in a history that is only ever appended to. So a reply
  that was cut off or refused is never added to the conversation at all.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import anthropic

from chorus.agents.brain import Abandon, Action, Conversation, Submit, ToolCall, ToolCalls
from chorus.agents.prompts import AGENT_SYSTEM_PROMPT
from chorus.agents.tools import SUBMIT_TOOL, TOOL_SCHEMAS

# The spec says 1500. Thinking tokens count toward the cap on this model, so 1500 could cut off
# a reply before any visible output; the prompt, not the cap, keeps answers short.
MAX_TOKENS = 4096
EFFORT = "low"
SDK_MAX_RETRIES = 4
BACKOFF_S: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0)
REQUEST_TIMEOUT_S = 90.0
MAX_INTERNAL_CALLS = 4  # model calls one next_action may make (nudge, cut-off retry, bad submit)

SUBMIT_ALONE = "Call submit_answer on its own, after the other tools return."
SUBMIT_ONCE = "Only one submit_answer per step. This one was ignored."
SUBMIT_MALFORMED = "submit_answer needs two strings: request (a label such as R1) and text. Call it again."
CUT_OFF = "Your reply was cut off. Be briefer."

_PASS_THROUGH = {
    "text": ("text",),
    "tool_use": ("id", "name", "input"),
    "thinking": ("thinking", "signature"),
    "redacted_thinking": ("data",),
}


def _get(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def block_to_param(block: Any) -> dict[str, Any] | None:
    """A response content block as the dict to send back. Thinking blocks are returned exactly
    as received (empty text included); an empty text block is dropped because the API rejects it."""
    if isinstance(block, dict):
        btype = block.get("type")
        if btype == "text" and not str(block.get("text", "")).strip():
            return None
        return block
    btype = _get(block, "type")
    if btype == "text" and not str(_get(block, "text", "")).strip():
        return None
    fields = _PASS_THROUGH.get(btype)
    if fields is None:
        dump = getattr(block, "model_dump", None)
        return dump(exclude_none=True) if callable(dump) else None
    out: dict[str, Any] = {"type": btype}
    for f in fields:
        out[f] = _get(block, f)
    return out


def is_retryable(error: BaseException) -> bool:
    """Rate limits, 5xx (including 529 overloaded) and connection errors or timeouts."""
    if isinstance(error, (anthropic.RateLimitError, anthropic.APIConnectionError)):
        return True
    return isinstance(error, anthropic.APIStatusError) and error.status_code >= 500


def context_tokens(usage: Any) -> int:
    """The size of the context the call read. With prompt caching, `input_tokens` counts only the
    uncached tail, so the cached parts are added back."""
    total = 0
    for name in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
        value = _get(usage, name)
        if isinstance(value, int) and not isinstance(value, bool):
            total += value
    return total


class LLMBrain:
    def __init__(
        self,
        client: Any,
        model: str,
        *,
        max_tokens: int = MAX_TOKENS,
        effort: str | None = EFFORT,
        system_prompt: str = AGENT_SYSTEM_PROMPT,
        tools: list[dict[str, Any]] | Callable[[], list[dict[str, Any]]] | None = None,
        backoff_s: tuple[float, ...] = BACKOFF_S,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        with_options = getattr(client, "with_options", None)
        self.client = (
            with_options(max_retries=SDK_MAX_RETRIES, timeout=REQUEST_TIMEOUT_S) if callable(with_options) else client
        )
        self.model = model
        self.max_tokens = max_tokens
        self.effort = effort
        self.system_prompt = system_prompt
        # A callable is asked before every model call: the chat's toolbox grows while agents work,
        # and a tool one agent created must be offered to every other agent on its next call.
        self._tools_source = tools if callable(tools) else None
        self._static_tools = list(TOOL_SCHEMAS if tools is None or callable(tools) else tools)
        self.backoff_s = backoff_s
        self._sleep = sleep
        self._nudged: dict[str, bool] = {}  # request label -> already asked once to call submit_answer
        self.calls = 0  # model calls made, for metrics and tests

    @property
    def tools(self) -> list[dict[str, Any]]:
        return list(self._tools_source()) if self._tools_source is not None else self._static_tools

    # ---- the model call ----

    def request_params(self, convo: Conversation) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            # Breakpoint 1: the tools and system prompt, identical for every agent.
            "system": [{"type": "text", "text": self.system_prompt, "cache_control": {"type": "ephemeral"}}],
            "tools": self.tools,
            # Breakpoint 2 (automatic): the conversation so far, re-read on the next step.
            "cache_control": {"type": "ephemeral"},
            "messages": convo.messages,
        }
        if self.effort:
            params["output_config"] = {"effort": self.effort}
        return params

    async def _call(self, convo: Conversation) -> Any:
        """One request, with the outer backoff of spec 6.2 on top of the SDK's own retries."""
        attempt = 0
        while True:
            try:
                self.calls += 1
                return await self.client.messages.create(**self.request_params(convo))
            except Exception as e:
                if not is_retryable(e) or attempt >= len(self.backoff_s):
                    raise  # survives the retries: the harness counts it as an agent crash
                await self._sleep(self.backoff_s[attempt])
                attempt += 1

    # ---- Brain protocol ----

    async def next_action(self, convo: Conversation) -> Action:
        cut_off_once = False
        for _ in range(MAX_INTERNAL_CALLS):
            convo.flush()
            convo.validate()
            response = await self._call(convo)
            usage = _get(response, "usage")
            if usage is not None:
                convo.input_tokens = context_tokens(usage)

            stop = _get(response, "stop_reason")
            if stop == "max_tokens":
                # The truncated message is dropped by never appending it.
                if cut_off_once:
                    return Abandon("response too long")
                cut_off_once = True
                convo.queue_text(CUT_OFF)
                continue
            if stop not in ("end_turn", "tool_use", "stop_sequence"):
                return Abandon(str(stop or "no stop reason"))  # refusal, pause_turn, context exceeded, ...

            blocks = [p for p in (block_to_param(b) for b in (_get(response, "content") or [])) if p is not None]
            uses = [b for b in blocks if b.get("type") == "tool_use"]
            label = convo.current_label or ""

            if not uses:
                text = "\n".join(b["text"] for b in blocks if b.get("type") == "text").strip()
                if text:
                    convo.add_assistant(blocks)  # without visible text there is nothing valid to append
                if self._nudged.get(label):
                    self._nudged[label] = False
                    return Submit(label, text, None) if text else Abandon("no answer produced")
                self._nudged[label] = True
                convo.queue_text(f"Call submit_answer to finish {label}.")
                continue

            convo.add_assistant(blocks)
            self._nudged[label] = False
            submits = [b for b in uses if str(b.get("name", "")).lower() == SUBMIT_TOOL]
            others = [b for b in uses if str(b.get("name", "")).lower() != SUBMIT_TOOL]

            if others:
                for s in submits:
                    convo.add_tool_result(s["id"], SUBMIT_ALONE, True)
                return ToolCalls([ToolCall(b["id"], str(b["name"]), _args(b)) for b in others])

            first, rest = submits[0], submits[1:]
            for s in rest:
                convo.add_tool_result(s["id"], SUBMIT_ONCE, True)
            args = _args(first)
            answer_for, answer = args.get("request"), args.get("text")
            if not isinstance(answer_for, str) or not isinstance(answer, str) or not answer.strip():
                convo.add_tool_result(first["id"], SUBMIT_MALFORMED, True)
                continue
            return Submit(answer_for.strip(), answer.strip(), first["id"])
        return Abandon("no usable action from the model")


def _args(block: dict[str, Any]) -> dict[str, Any]:
    value = block.get("input")
    return value if isinstance(value, dict) else {}
