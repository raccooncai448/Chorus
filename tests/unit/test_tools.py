"""The built-in tools and the runner: schemas, board reads, the toolbox primitives and the
dispatch of toolbox tools (with a fake sandbox; the real one is tested in tests/sandbox)."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from chorus.agents.sandbox import RunResult
from chorus.agents.toolbox import BUILTIN_TOOL_NAMES, Toolbox
from chorus.agents.tools import (
    SUBMIT_TOOL,
    TOOL_NAMES,
    TOOL_SCHEMAS,
    ToolContext,
    board_get,
    board_search,
    run_tool,
    tool_schemas,
)
from tests.helpers import Trace

SETTINGS = SimpleNamespace(TOOL_LATENCY_SCALE=0.0, MASSIVE_API_KEY=None, AGENT_MODEL="m")
CODE = "def run(args):\n    return {'echo': args}\n"
PARAMS = {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}


class FakeSandbox:
    def __init__(self, result: RunResult | None = None) -> None:
        self.result = result or RunResult(True, '{"ok":1}')
        self.runs: list[tuple[str, dict[str, Any], Any]] = []

    async def run(self, code: str, args: dict[str, Any], gateway: Any, **kw: Any) -> RunResult:
        self.runs.append((code, args, gateway))
        return self.result


def board() -> Trace:
    """R1 Alice (answered, then corrected), R2 Bob (answered), R3 Carol (working), R4 Dave (cancelled)."""
    tr = Trace()
    r1 = tr.new("Alice", "@Chorus how has BTC done over the last month? " + "x" * 100)
    r2 = tr.new("Bob", "@Chorus what's NVDA trading at?")
    tr.reply(r1.id, text="Alice, BTC is down 12% over 30 days.")
    tr.reply(r2.id, text="Bob, NVDA last traded at $129.54.")
    tr.amend(r1.id, "Alice", "make it 90 days")
    tr.reply(r1.id, text="Updated: Alice, BTC is down 30% over 90 days.")
    tr.new("Carol", "@Chorus compare ETH and SOL volatility")
    r4 = tr.new("Dave", "@Chorus AVAX price?")
    tr.cancel(r4.id, "Dave")
    return tr


def ctx_for(tr: Trace, toolbox: Toolbox | None = None, **kw: Any) -> ToolContext:
    return ToolContext(
        state=tr.state, chat_id=tr.chat_id, request_id="c:9", request_label="R3", agent_id="A3",
        toolbox=toolbox if toolbox is not None else Toolbox(), **kw,
    )


def test_builtin_schemas() -> None:
    assert TOOL_NAMES == ("list_tools", "create_tool", "board_search", "board_get", "delegate", SUBMIT_TOOL)
    assert set(TOOL_NAMES) == set(BUILTIN_TOOL_NAMES)  # the frontend's contract: anything else is a toolbox tool
    for t in TOOL_SCHEMAS:
        schema = t["input_schema"]
        assert t["description"] and schema["type"] == "object"
        assert schema["required"] == list(schema["properties"])
        if t["name"] != "create_tool":  # its `parameters` argument is a free-form object, so it cannot be strict
            assert t["strict"] is True and schema["additionalProperties"] is False
    assert list(TOOL_SCHEMAS[-1]["input_schema"]["properties"]) == ["request", "text"]
    assert list(TOOL_SCHEMAS[1]["input_schema"]["properties"]) == ["name", "description", "parameters", "code"]
    assert list(TOOL_SCHEMAS[4]["input_schema"]["properties"]) == ["task"]


def test_tool_list_is_builtins_then_the_toolbox_and_children_lose_two() -> None:
    box = Toolbox()
    assert tool_schemas(box) == TOOL_SCHEMAS and tool_schemas(None) == TOOL_SCHEMAS
    box.create("price_stats", "Stats.", PARAMS, CODE, "R1")
    names = [t["name"] for t in tool_schemas(box)]
    assert names == [*TOOL_NAMES, "price_stats"]
    child = [t["name"] for t in tool_schemas(box, child=True)]
    assert child == ["list_tools", "create_tool", "board_search", "board_get", "price_stats"]


def test_board_search_ranks_by_overlap_then_recency() -> None:
    tr = board()
    found = board_search(tr.state, "what you told Bob about NVDA")
    assert [f["label"] for f in found] == ["R2", "R4", "R3", "R1"]  # R2 matches; the rest by recency; nothing excluded
    assert found[0] == {
        "label": "R2", "requester": "Bob", "title": "@Chorus what's NVDA trading at?",
        "status": "active", "phase": "answered", "answered": True,
    }
    assert next(f["label"] for f in board_search(tr.state, "Alice BTC month")) == "R1"
    assert board_search(tr.state, "down 30% 90 days")[0]["label"] == "R1"  # the answer text counts too
    r1 = next(f for f in found if f["label"] == "R1")
    assert len(r1["title"]) == 80 and r1["title"].startswith("@Chorus how has BTC")
    by_label = {f["label"]: f for f in found}
    assert (by_label["R3"]["answered"], by_label["R4"]["status"]) == (False, "cancelled")
    assert [f["label"] for f in board_search(tr.state, "")] == ["R4", "R3", "R2", "R1"]


def test_board_search_returns_at_most_eight() -> None:
    tr = Trace()
    for i in range(11):
        tr.new("Alice", f"@Chorus ask number {i}")
    assert [f["label"] for f in board_search(tr.state, "ask")] == [f"R{i}" for i in range(11, 3, -1)]


def test_board_get_returns_turns_and_the_latest_answer() -> None:
    tr = board()
    got = board_get(tr.state, " r1 ")
    assert got is not None
    assert [(t["sender"], t["text"][:16]) for t in got["turns"]] == [("Alice", "@Chorus how has "), ("Alice", "make it 90 days")]
    assert got["answer"]["text"] == "Updated: Alice, BTC is down 30% over 90 days." and got["answer"]["kind"] == "correction"
    assert got["status"] == "active" and got["answered"] is True
    r3 = board_get(tr.state, "R3")
    assert r3 is not None and r3["answer"] is None and r3["phase"] == "queued"
    assert board_get(tr.state, "R9") is None


async def test_board_tools_through_the_runner() -> None:
    tr = board()
    before = tr.state.model_dump()
    ctx = ctx_for(tr)
    res = await run_tool("board_search", {"query": "Bob NVDA"}, SETTINGS, ctx)
    assert not res.is_error and json.loads(res.text)["requests"][0]["label"] == "R2"
    res = await run_tool("board_get", {"label": "R2"}, SETTINGS, ctx)
    assert json.loads(res.text)["answer"]["text"] == "Bob, NVDA last traded at $129.54."
    res = await run_tool("board_get", {"label": "R77"}, SETTINGS, ctx)
    assert res.is_error and "Unknown request label 'R77'" in res.text and "R1, R2, R3, R4" in res.text
    assert (await run_tool("board_search", {}, SETTINGS, ctx)).is_error
    assert tr.state.model_dump() == before  # read-only


async def test_create_list_and_call_a_toolbox_tool() -> None:
    tr, box, sandbox = board(), Toolbox(), FakeSandbox()
    ctx = ctx_for(tr, box)
    empty = json.loads((await run_tool("list_tools", {}, SETTINGS, ctx)).text)
    assert empty["tools"] == [] and "empty" in empty["note"]

    res = await run_tool("create_tool", {"name": "price_stats", "description": "Stats.", "parameters": PARAMS, "code": CODE}, SETTINGS, ctx)
    assert not res.is_error and json.loads(res.text)["created"] == "price_stats(symbol: string)"
    assert box.get("price_stats").author == "R3"  # type: ignore[union-attr]

    async def gateway(path: Any, params: Any) -> Any:
        return {}

    res = await run_tool("Price_Stats", {"symbol": "BTC", "_sub": 2}, SETTINGS, ctx, sandbox=sandbox, gateway=gateway)
    assert (res.text, res.is_error) == ('{"ok":1}', False)
    assert sandbox.runs == [(CODE, {"symbol": "BTC"}, gateway)]  # `_sub` is a logging tag, not an argument

    listing = json.loads((await run_tool("list_tools", {}, SETTINGS, ctx)).text)["tools"]
    assert listing == [{"name": "price_stats", "description": "Stats.", "parameters": PARAMS, "author": "R3", "version": 1, "times_used": 1}]

    failing = FakeSandbox(RunResult(False, "KeyError: 'c' (line 3: x = b['c'])"))
    res = await run_tool("price_stats", {"symbol": "ZZ"}, SETTINGS, ctx, sandbox=failing, gateway=gateway)
    assert res.is_error and "KeyError" in res.text and box.get("price_stats").uses == 2  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("args", "needle"),
    [
        ({"name": "submit_answer", "description": "d", "parameters": PARAMS, "code": CODE}, "reserved"),
        ({"name": "ok_name", "description": "d", "parameters": PARAMS, "code": "import socket\ndef run(args):\n    return 1"}, "import of 'socket'"),
        ({"name": "ok_name", "description": "d", "parameters": PARAMS}, "code must be Python source"),
        ({"name": "ok_name", "description": "d", "parameters": {"type": "object", "properties": {"a": {"type": "x"}}}, "code": CODE}, "parameters"),
    ],
)
async def test_a_rejected_tool_is_an_error_result_and_is_not_stored(args: dict[str, Any], needle: str) -> None:
    box = Toolbox()
    res = await run_tool("create_tool", args, SETTINGS, ctx_for(board(), box))
    assert res.is_error and res.text.startswith("Tool not created:") and needle in res.text and len(box) == 0


async def test_parameters_may_arrive_as_a_json_string() -> None:
    box = Toolbox()
    args = {"name": "ok_name", "description": "d", "parameters": json.dumps(PARAMS), "code": CODE}
    assert not (await run_tool("create_tool", args, SETTINGS, ctx_for(board(), box))).is_error
    assert box.schemas()[0]["input_schema"] == PARAMS


async def test_errors_are_results_not_exceptions() -> None:
    ctx = ctx_for(board())
    res = await run_tool("get_funding_rates", {"asset": "BTC"}, SETTINGS, ctx)
    assert res.is_error and "Unknown tool 'get_funding_rates'" in res.text and "create_tool" in res.text
    res = await run_tool(SUBMIT_TOOL, {"request": "R1", "text": "hi"}, SETTINGS, ctx)
    assert res.is_error and "handled by the harness" in res.text
    assert (await run_tool("list_tools", "nope", SETTINGS, ctx)).is_error  # type: ignore[arg-type]
    # without a context (a bare runner call) nothing is available, and nothing raises
    assert (await run_tool("list_tools", {}, SETTINGS)).is_error
    # a sub-agent can neither post nor delegate
    child = ctx.child()
    assert "not available to a sub-agent" in (await run_tool("delegate", {"task": "x"}, SETTINGS, child)).text
    assert "not available to a sub-agent" in (await run_tool(SUBMIT_TOOL, {}, SETTINGS, child)).text
    # delegate with no model client is an error result
    assert "not available here" in (await run_tool("delegate", {"task": "x"}, SETTINGS, ctx)).text


async def test_without_a_market_key_a_tool_gets_a_clear_error() -> None:
    """The default gateway for settings with no key: market() fails with words, not a crash."""
    from chorus.agents import massive

    with pytest.raises(massive.MassiveError, match="No market-data key"):
        await massive.client_for(SETTINGS).get("/v2/aggs/ticker/AAPL/prev")
