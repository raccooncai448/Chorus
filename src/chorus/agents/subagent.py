"""delegate: a one-shot sub-agent (a child model loop) run as a tool of a worker agent.

A child is not an agent of the chat: it is not on the board, gets no wake-ups, never posts and
cannot delegate. It has its own fresh message list, the chat's shared toolbox (it may use and
create tools) and the board read tools. Every model call it makes takes the engine's
`llm_permits`, so children cannot starve other threads. Its tool calls are logged as ordinary
tool_started / tool_finished events of the parent, with `_sub` (the delegate call's 1-based
index within the parent's step) added to args. Any failure comes back as an error ToolResult.
"""
from __future__ import annotations

import asyncio
from typing import Any

from chorus.agents.brain import ToolResult, call_runner
from chorus.agents.llm_brain import EFFORT, block_to_param
from chorus.agents.prompts import SUB_AGENT_SYSTEM_PROMPT
from chorus.agents.tools import CHILD_EXCLUDED, ToolContext, tool_schemas

MAX_CHILD_STEPS = 6
# The brief says about 1500. Thinking counts toward the cap on the agent model and a child may
# have to write a tool, so the cap is higher; the prompt keeps the summary short.
CHILD_MAX_TOKENS = 3000
MAX_SUMMARY_CHARS = 6000
LAST_STEP = "This is your last step. Reply now with your summary as plain text; do not call a tool."


def _text(blocks: list[dict[str, Any]]) -> str:
    return "\n".join(str(b.get("text", "")) for b in blocks if b.get("type") == "text").strip()


async def _child_tool(ctx: ToolContext, settings: Any, name: str, args: dict[str, Any]) -> ToolResult:
    """One tool call made by the child, logged under the parent with `_sub`."""
    logged = {**args, "_sub": ctx.sub or 1}
    now = ctx.now or (lambda: asyncio.get_running_loop().time())
    if ctx.emit is not None:
        ctx.emit("tool_started", tool=name, args=logged)
    t0 = now()
    if name.strip().lower() in CHILD_EXCLUDED:
        res = ToolResult(f"{name} is not available to a sub-agent. Reply with your summary as plain text.", True)
    elif ctx.runner is None:
        res = ToolResult(f"Unknown tool: {name}", True)
    else:
        try:
            res = await call_runner(ctx.runner, name, args, settings, ctx.child())
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - a tool failure is a result the child can read
            res = ToolResult(f"Tool error: {type(e).__name__}", True)
    if ctx.emit is not None:
        ctx.emit("tool_finished", tool=name, ms=round((now() - t0) * 1000.0, 3), ok=not res.is_error)
    return res


async def run_delegate(task: object, settings: Any, ctx: ToolContext) -> ToolResult:
    if not isinstance(task, str) or not task.strip():
        return ToolResult("delegate needs a non-empty string: task.", True)
    if ctx.client is None or ctx.llm_permits is None:
        return ToolResult("delegate is not available here (no model client).", True)
    model = ctx.model or getattr(settings, "AGENT_MODEL", None)
    messages: list[dict[str, Any]] = [{"role": "user", "content": [{"type": "text", "text": task.strip()}]}]
    try:
        for step in range(MAX_CHILD_STEPS):
            params: dict[str, Any] = {
                "model": model,
                "max_tokens": CHILD_MAX_TOKENS,
                "system": [{"type": "text", "text": SUB_AGENT_SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
                "tools": tool_schemas(ctx.toolbox, child=True),  # rebuilt every call: the toolbox may have grown
                "messages": messages,
            }
            if EFFORT:
                params["output_config"] = {"effort": EFFORT}
            async with ctx.llm_permits:
                response = await ctx.client.messages.create(**params)
            stop = getattr(response, "stop_reason", None)
            raw = getattr(response, "content", None) or []
            blocks = [p for p in (block_to_param(b) for b in raw) if p is not None]
            uses = [b for b in blocks if b.get("type") == "tool_use"]
            if stop == "max_tokens":
                text = _text(blocks)
                if text:
                    return ToolResult(text[:MAX_SUMMARY_CHARS] + "\n[the sub-agent's reply was cut off]")
                return ToolResult("Sub-agent failed: its reply was cut off before it finished.", True)
            if stop not in ("end_turn", "tool_use", "stop_sequence"):
                return ToolResult(f"Sub-agent failed: {stop or 'no stop reason'}.", True)
            if not uses:
                text = _text(blocks)
                if not text:
                    return ToolResult("Sub-agent failed: it returned no summary.", True)
                return ToolResult(text[:MAX_SUMMARY_CHARS])
            if step == MAX_CHILD_STEPS - 1:
                break
            messages.append({"role": "assistant", "content": blocks})
            results = await asyncio.gather(
                *(
                    _child_tool(ctx, settings, str(b.get("name", "")), b["input"] if isinstance(b.get("input"), dict) else {})
                    for b in uses
                )
            )
            content: list[dict[str, Any]] = []
            for b, res in zip(uses, results):
                block: dict[str, Any] = {"type": "tool_result", "tool_use_id": b["id"], "content": res.text or "ok"}
                if res.is_error:
                    block["is_error"] = True
                content.append(block)
            if step == MAX_CHILD_STEPS - 2:
                content.append({"type": "text", "text": LAST_STEP})
            messages.append({"role": "user", "content": content})
        return ToolResult(f"Sub-agent failed: no summary after {MAX_CHILD_STEPS} steps.", True)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - a child error is an error result, never a crash of the parent
        status = getattr(e, "status_code", None)
        return ToolResult(
            f"Sub-agent failed: {type(e).__name__}" + (f" (HTTP {status})" if status is not None else "") + ".", True
        )
