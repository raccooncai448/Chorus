"""The shared toolbox: the validator, the registry and rebuilding it from the event log."""
from __future__ import annotations

import pytest

from chorus import events as ev
from chorus.agents.prompts import TOOLBOX_GUIDE
from chorus.agents.toolbox import (
    MAX_CODE_BYTES,
    MAX_TOOLS,
    Toolbox,
    ToolRejected,
    validate_code,
    validate_parameters,
    validate_tool,
)

GOOD = """
import math, statistics
from collections import defaultdict

def helper(xs):
    return [math.log(b / a) for a, b in zip(xs, xs[1:])]

def run(args):
    data = market("/v2/aggs/ticker/" + ticker(args["symbol"]) + "/prev")
    closes = [b["c"] for b in data.get("results") or []]
    return {"n": len(closes), "sd": statistics.pstdev(helper(closes)) if len(closes) > 2 else None}
"""
PARAMS = {"type": "object", "properties": {"symbol": {"type": "string", "description": "e.g. BTC"}}, "required": ["symbol"]}


def test_a_good_tool_is_accepted_and_cleaned() -> None:
    name, desc, params, code = validate_tool("price_stats", " Stats for one symbol. ", {**PARAMS, "additionalProperties": False, "$schema": "x"}, GOOD)
    assert (name, desc, code) == ("price_stats", "Stats for one symbol.", GOOD)
    assert params == PARAMS  # unknown schema keywords are dropped: the API must accept it as is
    assert validate_parameters('{"type":"object","properties":{}}') == {"type": "object", "properties": {}, "required": []}
    assert validate_parameters({})["type"] == "object"


def test_the_prompt_example_is_a_valid_tool() -> None:
    code = TOOLBOX_GUIDE.split("and code:\n\n", 1)[1]
    assert validate_code(code) == code


@pytest.mark.parametrize(
    "code, needle",
    [
        ("import os\ndef run(args):\n    return 1", "import of 'os'"),
        ("import subprocess as s\ndef run(args):\n    return 1", "not allowed"),
        ("from os import path\ndef run(args):\n    return 1", "not allowed"),
        ("from statistics import sys\ndef run(args):\n    return 1", "cannot be imported"),
        ("import statistics\ndef run(args):\n    return statistics.sys", "attribute 'sys'"),
        ("def run(args):\n    return ().__class__", "attribute '__class__'"),
        ("def run(args):\n    return args._private", "attribute '_private'"),
        ("def run(args):\n    return eval('1')", "'eval'"),
        ("def run(args):\n    return exec('1')", "'exec'"),
        ("def run(args):\n    return open('/etc/passwd').read()", "'open'"),
        ("def run(args):\n    return __import__('os')", "'__import__'"),
        ("def run(args):\n    return globals()", "'globals'"),
        ("def run(args):\n    return compile('1', 'x', 'eval')", "'compile'"),
        ("def run(args):\n    return input()", "'input'"),
        ("def run(args):\n    return getattr(args, 'x')", "'getattr'"),
        ("def run(args):\n    return '{0.__class__}'.format(args)", "'__'"),
        ("class A:\n    pass\ndef run(args):\n    return 1", "ClassDef"),
        ("async def run(args):\n    return 1", "AsyncFunctionDef"),
        ("def run(args):\n    return (", "syntax error on line"),
        ("def main(args):\n    return 1", "exactly one top-level function"),
        ("def run(a, b):\n    return 1", "exactly one argument"),
        ("def run(*args):\n    return 1", "exactly one argument"),
        ("", "must be Python source"),
        ("def run(args):\n    return 1\n" + "# pad\n" * (MAX_CODE_BYTES // 6 + 10), "larger than"),
    ],
)
def test_bad_code_is_rejected_with_a_fixable_message(code: str, needle: str) -> None:
    with pytest.raises(ToolRejected) as e:
        validate_code(code)
    assert needle in str(e.value)


@pytest.mark.parametrize(
    "name", ["submit_answer", "delegate", "board_get", "board_search", "create_tool", "list_tools", "noop", "market", "Bad", "x", "has space", "_x1", 7, "a" * 60],
)
def test_reserved_and_malformed_names_are_rejected(name: object) -> None:
    with pytest.raises(ToolRejected):
        validate_tool(name, "d", PARAMS, GOOD)


@pytest.mark.parametrize(
    "params",
    [
        "not json", [], {"type": "array"}, {"type": "object", "properties": {"a": {"type": "date"}}},
        {"type": "object", "properties": {"a": {}}}, {"type": "object", "properties": {"a b": {"type": "string"}}},
        {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["b"]},
        {"type": "object", "properties": {"a": {"type": "string", "enum": []}}},
        {"type": "object", "properties": {f"p{i}": {"type": "string", "description": "x" * 200} for i in range(40)}},
    ],
)
def test_bad_parameter_schemas_are_rejected(params: object) -> None:
    with pytest.raises(ToolRejected, match="parameters"):
        validate_parameters(params)


def test_description_is_required_and_bounded() -> None:
    with pytest.raises(ToolRejected, match="description"):
        validate_tool("abc", "", PARAMS, GOOD)
    with pytest.raises(ToolRejected, match="description"):
        validate_tool("abc", "x" * 2000, PARAMS, GOOD)


def test_registry_versions_replacement_and_usage() -> None:
    box = Toolbox()
    assert box.schemas() == [] and box.listing() == []
    a = box.create("price_stats", "v1", PARAMS, GOOD, "R1")
    box.create("other_tool", "o", PARAMS, GOOD, "R2")
    assert (a.version, a.author, a.uses) == (1, "R1", 0) and a.signature() == "price_stats(symbol: string)"
    box.used("price_stats")
    box.used("price_stats")
    box.used("missing")
    b = box.create("price_stats", "v2 by someone else", PARAMS, GOOD, "R3")  # any agent may replace it
    assert (b.version, b.author, b.uses, b.description) == (2, "R3", 2, "v2 by someone else")
    assert [t["name"] for t in box.schemas()] == ["price_stats", "other_tool"]  # keeps its place
    assert box.schemas()[0] == {"name": "price_stats", "description": "v2 by someone else", "input_schema": PARAMS}
    assert box.listing()[0] == {
        "name": "price_stats", "description": "v2 by someone else", "parameters": PARAMS,
        "author": "R3", "version": 2, "times_used": 2,
    }
    with pytest.raises(ToolRejected):
        box.create("price_stats", "v3", PARAMS, "import os\ndef run(args):\n    return 1", "R4")
    assert box.get("price_stats").version == 2  # type: ignore[union-attr]  # a rejected replacement changes nothing


def test_the_toolbox_has_a_size_limit() -> None:
    box = Toolbox()
    for i in range(MAX_TOOLS):
        box.create(f"tool_{i}", "d", PARAMS, GOOD, "R1")
    with pytest.raises(ToolRejected, match="full"):
        box.create("one_more", "d", PARAMS, GOOD, "R1")
    assert box.create("tool_0", "replacing is still fine", PARAMS, GOOD, "R1").version == 2


def _events(chat: str = "c") -> list[object]:
    def started(agent: str, rid: str, tool: str, args: dict) -> object:
        return ev.make("tool_started", f"agent:{agent}", chat, agent_id=agent, request_id=rid, tool=tool, args=args)

    def finished(agent: str, rid: str, tool: str, ok: bool) -> object:
        return ev.make("tool_finished", f"agent:{agent}", chat, agent_id=agent, request_id=rid, tool=tool, ms=1.0, ok=ok)

    make = {"name": "price_stats", "description": "v1", "parameters": PARAMS, "code": GOOD}
    bad = {"name": "broken", "description": "d", "parameters": PARAMS, "code": "import os"}
    return [
        started("A1", "c:1", "create_tool", make), finished("A1", "c:1", "create_tool", True),
        started("A1", "c:1", "create_tool", bad), finished("A1", "c:1", "create_tool", False),
        started("A1", "c:1", "price_stats", {"symbol": "BTC"}), finished("A1", "c:1", "price_stats", True),
        started("A2", "c:3", "price_stats", {"symbol": "ETH", "_sub": 1}), finished("A2", "c:3", "price_stats", False),
        # two creations in flight at once by two agents, finishing in the other order
        started("A2", "c:3", "create_tool", {**make, "description": "v2", "_sub": 2}),
        started("A1", "c:1", "create_tool", {**make, "name": "second_tool"}),
        finished("A1", "c:1", "create_tool", True), finished("A2", "c:3", "create_tool", True),
        started("A1", "c:1", "list_tools", {}), finished("A1", "c:1", "list_tools", True),
    ]


def test_rebuild_from_events_and_from_wire_rows() -> None:
    events = _events()
    box = Toolbox().rebuild(events, {"c:1": "R1", "c:3": "R2"})
    assert list(box.tools) == ["price_stats", "second_tool"] and "broken" not in box
    stats = box.get("price_stats")
    assert stats is not None and (stats.version, stats.author, stats.uses, stats.description) == (2, "R2", 2, "v2")
    assert box.get("second_tool").author == "R1"  # type: ignore[union-attr]
    rows = [{"type": e.type, "payload": e.payload.model_dump()} for e in events]  # type: ignore[attr-defined]
    again = Toolbox().rebuild(rows, {"c:1": "R1", "c:3": "R2"})
    assert again.listing() == box.listing()
    assert Toolbox().rebuild([]).listing() == []
