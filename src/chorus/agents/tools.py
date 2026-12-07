"""Agent tools (spec 6.3): the built-in tool schemas and the engine's injected tool runner.

There are no preset market-data tools. The built-ins are the system primitives:

    submit_answer            post the answer (handled by the harness, never here)
    board_search, board_get  read other requests of the same chat (read-only)
    delegate                 run a one-shot sub-agent (agents/subagent.py)
    create_tool, list_tools  the chat's shared toolbox (agents/toolbox.py)

Any other tool name is a toolbox tool: code an agent of this chat wrote, run in the sandbox
(agents/sandbox.py), whose only way out is `market()`, served by the Massive gateway.

`run_tool(name, args, settings, ctx)` never raises for bad model input: every problem comes
back as an error ToolResult the model can read and relay. `ctx` is optional so a runner with
the old three-argument shape, and the simulator, keep working.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from chorus.agents import massive
from chorus.agents.brain import ToolResult
from chorus.agents.sandbox import SANDBOX, Gateway
from chorus.agents.toolbox import ALLOWED_IMPORTS, BUILTIN_TOOL_NAMES, Toolbox, ToolRejected
from chorus.state import ChatState, Request

SUBMIT_TOOL = "submit_answer"
DELEGATE_TOOL = "delegate"
CHILD_EXCLUDED: tuple[str, ...] = (SUBMIT_TOOL, DELEGATE_TOOL)
BOARD_SEARCH_LIMIT = 8
TITLE_CHARS = 80


@dataclass
class ToolContext:
    """What a tool may see of the chat it runs in. Built by the harness for every call."""

    state: ChatState
    chat_id: str
    request_id: str
    request_label: str
    agent_id: str
    toolbox: Toolbox
    client: Any | None = None  # the Anthropic client, for delegate
    model: str | None = None
    llm_permits: Any | None = None  # the engine's semaphore: every model call takes it
    emit: Callable[..., None] | None = None  # emit(event_type, **payload); agent_id and request_id are filled in
    now: Callable[[], float] | None = None
    runner: Any | None = None  # the chat's tool runner, for a sub-agent's own tool calls
    sub: int | None = None  # for delegate: its 1-based index among the delegate calls of the step
    is_child: bool = False  # set for calls made by a sub-agent

    def child(self) -> ToolContext:
        return replace(self, is_child=True)


def _schema(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


BUILTIN_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "list_tools",
        "description": (
            "The chat's shared toolbox in detail: every tool the agents have written so far, with its "
            "description, parameter schema, author (request label), version and times used."
        ),
        "strict": True,
        "input_schema": _schema({}),
    },
    {
        "name": "create_tool",
        "description": (
            "Write a new tool and save it to the chat's shared toolbox, where every agent can call it by name "
            "from its next step on. Creating a name that exists replaces that tool (new version). "
            "`code` is Python source defining `def run(args: dict)` that returns a JSON-serialisable value "
            "(dict, list, str or number; keep it compact, at most about 20 KB). Inside the code these are "
            "available without import: market(path, params=None) -> dict (GET on the market-data REST API; "
            "raises ToolError on failure), today() and days_ago(n) (ISO dates, UTC), ticker(symbol) "
            "('BTC' -> 'X:BTCUSD', 'AAPL' -> 'AAPL'), ToolError. Allowed imports: "
            + ", ".join(ALLOWED_IMPORTS)
            + ". No file, network, os or sys access, no names or attributes with underscores at the start. "
            "The result says whether the tool was accepted; if not, fix what it names and create it again."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "snake_case, unique in the chat, e.g. price_history."},
                "description": {
                    "type": "string",
                    "description": "What it does, its inputs and what it returns, for the other agents who will use it.",
                },
                "parameters": {
                    "type": "object",
                    "description": (
                        "JSON Schema of the tool's input: {\"type\":\"object\",\"properties\":{...},\"required\":[...]}. "
                        "Property types: string, integer, number, boolean, array, object."
                    ),
                },
                "code": {"type": "string", "description": "Python source defining def run(args): ..."},
            },
            "required": ["name", "description", "parameters", "code"],
        },
    },
    {
        "name": "board_search",
        "description": (
            "Find other requests in this chat (any requester, any agent, your own included): up to 8, ranked "
            "by keyword overlap with `query`, then recency. Each has its label, requester, title, status and "
            "whether it was answered. Use board_get for the full text."
        ),
        "strict": True,
        "input_schema": _schema({"query": {"type": "string", "description": "Keywords, e.g. 'Bob BTC'."}}),
    },
    {
        "name": "board_get",
        "description": (
            "One request of this chat by label: its messages (seq, sender, text), its status, and the latest "
            "answer or correction posted for it, if any."
        ),
        "strict": True,
        "input_schema": _schema({"label": {"type": "string", "description": "Request label such as R2."}}),
    },
    {
        "name": DELEGATE_TOOL,
        "description": (
            "Hand one self-contained sub-task to a sub-agent and get back its factual summary. The sub-agent "
            "has the shared toolbox and the board, sees nothing of your conversation, and cannot post to the "
            "chat. Several delegate calls in one step run in parallel."
        ),
        "strict": True,
        "input_schema": _schema(
            {"task": {"type": "string", "description": "Exactly what to find out, with every detail it needs."}}
        ),
    },
    {
        "name": SUBMIT_TOOL,
        "description": (
            "Post your finished answer for one request to the chat. Call it on its own, after every other "
            "tool has returned. The result says whether it was posted; if it is an error, do what it says "
            "and call submit_answer again."
        ),
        "strict": True,
        "input_schema": _schema(
            {
                "request": {"type": "string", "description": "Label of the request you are answering, such as R2."},
                "text": {"type": "string", "description": "The complete answer, exactly as it should appear in the chat."},
            }
        ),
    },
]

# The static part of every agent's tool list. The toolbox's tools are appended per model call.
TOOL_SCHEMAS = BUILTIN_SCHEMAS
TOOL_NAMES: tuple[str, ...] = tuple(t["name"] for t in BUILTIN_SCHEMAS)
assert set(TOOL_NAMES) == set(BUILTIN_TOOL_NAMES)


def tool_schemas(toolbox: Toolbox | None = None, *, child: bool = False) -> list[dict[str, Any]]:
    """The `tools` array for one model call: the built-ins (a stable, cacheable prefix), then the
    chat's toolbox as it is right now. A sub-agent gets neither submit_answer nor delegate."""
    base = [t for t in BUILTIN_SCHEMAS if not (child and t["name"] in CHILD_EXCLUDED)]
    return base + (toolbox.schemas() if toolbox is not None else [])


def _ok(payload: Any) -> ToolResult:
    return ToolResult(text=json.dumps(payload, separators=(",", ":")), is_error=False)


def _err(text: str) -> ToolResult:
    return ToolResult(text=text, is_error=True)


# ---- board reads ----

_WORD_RE = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from", "has", "have", "i", "in", "is", "it",
        "me", "my", "of", "on", "or", "s", "so", "t", "that", "the", "their", "them", "then", "they", "this", "to",
        "was", "we", "were", "what", "when", "which", "who", "with", "you", "your", "about", "told", "said", "asked",
    }
)


def _words(text: str) -> set[str]:
    return {w for w in _WORD_RE.findall(text.lower()) if w not in _STOP}


def _reply_text(state: ChatState, r: Request) -> str | None:
    m = state.messages.get(r.last_reply_seq) if r.last_reply_seq is not None else None
    return m.text if m is not None else None


def _entry(r: Request) -> dict[str, Any]:
    first = r.turns[0].text if r.turns else ""
    return {
        "label": r.label, "requester": r.requester, "title": first[:TITLE_CHARS],
        "status": r.status, "phase": r.phase, "answered": r.emitted is not None,
    }


def board_search(state: ChatState, query: str) -> list[dict[str, Any]]:
    want = _words(query)
    scored: list[tuple[int, int, Request]] = []
    for r in state.requests.values():
        hay = " ".join([r.label, r.requester, *(f"{t.sender} {t.text}" for t in r.turns), _reply_text(state, r) or ""])
        scored.append((len(want & _words(hay)), r.origin_seq, r))
    scored.sort(key=lambda s: (-s[0], -s[1]))
    return [_entry(r) for _, _, r in scored[:BOARD_SEARCH_LIMIT]]


def board_get(state: ChatState, label: str) -> dict[str, Any] | None:
    wanted = label.strip().upper()
    for r in state.requests.values():
        if r.label.upper() == wanted:
            out = _entry(r)
            out["turns"] = [{"seq": t.seq, "sender": t.sender, "text": t.text} for t in r.turns]
            m = state.messages.get(r.last_reply_seq) if r.last_reply_seq is not None else None
            out["answer"] = {"seq": m.seq, "kind": m.reply_kind, "text": m.text} if m is not None else None
            return out
    return None


# ---- the runner ----


async def run_tool(
    name: str,
    args: dict[str, Any],
    settings: Any,
    ctx: ToolContext | None = None,
    *,
    sandbox: Any | None = None,
    gateway: Gateway | None = None,
) -> ToolResult:
    """Execute one tool call. `sandbox` and `gateway` are injection points for tests."""
    tool = str(name).strip().lower()
    if not isinstance(args, dict):
        return _err("Tool arguments must be a JSON object.")
    try:
        if tool == SUBMIT_TOOL:
            if ctx is not None and ctx.is_child:
                return _err("submit_answer is not available to a sub-agent. Reply with your summary as plain text.")
            return _err("submit_answer is handled by the harness; call it on its own, after the other tools return.")
        if ctx is None:
            return _err(f"Unknown tool {name!r}: no tools are available here.")
        if tool == "board_search":
            query = args.get("query")
            if not isinstance(query, str):
                return _err("board_search needs a string: query.")
            return _ok({"requests": board_search(ctx.state, query)})
        if tool == "board_get":
            label = args.get("label")
            found = board_get(ctx.state, label) if isinstance(label, str) else None
            if found is None:
                known = ", ".join(r.label for r in ctx.state.requests.values()) or "none"
                return _err(f"Unknown request label {label!r}. Labels in this chat: {known}.")
            return _ok(found)
        if tool == "list_tools":
            listing = ctx.toolbox.listing()
            if not listing:
                return _ok({"tools": [], "note": "The toolbox is empty. Write what you need with create_tool."})
            return _ok({"tools": listing})
        if tool == "create_tool":  # synchronous on purpose: its two events are adjacent in the log
            try:
                spec = ctx.toolbox.create(
                    args.get("name"), args.get("description"), args.get("parameters"), args.get("code"),
                    ctx.request_label,
                )
            except ToolRejected as e:
                return _err(f"Tool not created: {e}")
            return _ok({"created": spec.signature(), "version": spec.version, "note": "Call it by name from your next step."})
        if tool == DELEGATE_TOOL:
            if ctx.is_child:
                return _err("delegate is not available to a sub-agent.")
            from chorus.agents.subagent import run_delegate

            return await run_delegate(args.get("task"), settings, ctx)
        made = ctx.toolbox.get(tool)
        if made is None:
            have = ", ".join(ctx.toolbox.tools) or "none yet"
            return _err(
                f"Unknown tool {name!r}. Built-in: {', '.join(TOOL_NAMES)}. In the toolbox: {have}. "
                "Write the tool you need with create_tool."
            )
        ctx.toolbox.used(made.name)
        clean = {k: v for k, v in args.items() if k != "_sub"}
        fetch = gateway if gateway is not None else massive.client_for(settings).get
        result = await (sandbox or SANDBOX).run(made.code, clean, fetch)
        return ToolResult(result.text or "null", not result.ok)
    except (TypeError, ValueError) as e:
        return _err(f"Bad arguments for {tool}: {e}")
