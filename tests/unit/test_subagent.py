"""delegate: the child model loop with a stub Anthropic client."""
from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from typing import Any

from chorus.agents.brain import ToolResult
from chorus.agents.subagent import CHILD_MAX_TOKENS, LAST_STEP, MAX_CHILD_STEPS, run_delegate
from chorus.agents.toolbox import Toolbox
from chorus.agents.tools import ToolContext, run_tool
from chorus.state import ChatState

SETTINGS = SimpleNamespace(AGENT_MODEL="agent-model", MASSIVE_API_KEY=None)
CODE = "def run(args):\n    return 1\n"
PARAMS = {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]}


def text(t: str) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=t)


def tool(id: str, name: str, **args: Any) -> SimpleNamespace:
    return SimpleNamespace(type="tool_use", id=id, name=name, input=args)


def reply(*blocks: Any, stop: str | None = None) -> SimpleNamespace:
    if stop is None:
        stop = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
    return SimpleNamespace(content=list(blocks), stop_reason=stop, usage=SimpleNamespace(input_tokens=10))


class Stub:
    def __init__(self, *responses: Any, permits: asyncio.Semaphore | None = None) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []
        self.permits = permits
        self.held: list[bool] = []
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **params: Any) -> Any:
        self.requests.append(copy.deepcopy(params))
        if self.permits is not None:
            self.held.append(self.permits.locked())
        nxt = self.responses.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt


def make_ctx(client: Any, runner: Any = None, toolbox: Toolbox | None = None, sub: int = 1, permits: Any = None):
    emitted: list[tuple[str, dict[str, Any]]] = []
    ctx = ToolContext(
        state=ChatState(chat_id="c"), chat_id="c", request_id="c:1", request_label="R1", agent_id="A1",
        toolbox=toolbox if toolbox is not None else Toolbox(), client=client, model="agent-model",
        llm_permits=permits or asyncio.Semaphore(1), emit=lambda typ, **p: emitted.append((typ, p)),
        now=lambda: 0.0, runner=runner or run_tool, sub=sub,
    )
    return ctx, emitted


async def test_child_loop_runs_tools_and_returns_its_final_text() -> None:
    calls: list[tuple[str, dict[str, Any], bool]] = []

    async def runner(name: str, args: dict[str, Any], settings: Any, ctx: ToolContext) -> ToolResult:
        calls.append((name, args, ctx.is_child))
        return ToolResult(f"{name}:{args['symbol']}", is_error=args["symbol"] == "ZZ")

    box = Toolbox()
    box.create("price_stats", "Stats.", PARAMS, CODE, "R1")
    client = Stub(
        reply(tool("t1", "price_stats", symbol="BTC"), tool("t2", "price_stats", symbol="ZZ")),
        reply(text("BTC: -12% over 30d. ZZ: no data.")),
    )
    ctx, emitted = make_ctx(client, runner, box, sub=3)
    res = await run_delegate("30-day return for BTC and ZZ", SETTINGS, ctx)
    assert (res.text, res.is_error) == ("BTC: -12% over 30d. ZZ: no data.", False)
    assert calls == [("price_stats", {"symbol": "BTC"}, True), ("price_stats", {"symbol": "ZZ"}, True)]

    first, second = client.requests
    assert first["model"] == "agent-model" and first["max_tokens"] == CHILD_MAX_TOKENS
    assert "sub-agent of Chorus" in first["system"][0]["text"]
    assert first["messages"] == [{"role": "user", "content": [{"type": "text", "text": "30-day return for BTC and ZZ"}]}]
    names = [t["name"] for t in first["tools"]]
    assert "submit_answer" not in names and "delegate" not in names  # no posting, no recursion
    assert names == ["list_tools", "create_tool", "board_search", "board_get", "price_stats"]
    results = second["messages"][-1]["content"]
    assert [(b["tool_use_id"], b["content"], b.get("is_error", False)) for b in results] == [
        ("t1", "price_stats:BTC", False), ("t2", "price_stats:ZZ", True),
    ]
    # logged as the parent's ordinary tool events, tagged with the delegate's index
    assert emitted == [
        ("tool_started", {"tool": "price_stats", "args": {"symbol": "BTC", "_sub": 3}}),
        ("tool_finished", {"tool": "price_stats", "ms": 0.0, "ok": True}),
        ("tool_started", {"tool": "price_stats", "args": {"symbol": "ZZ", "_sub": 3}}),
        ("tool_finished", {"tool": "price_stats", "ms": 0.0, "ok": False}),
    ]


async def test_child_cannot_submit_or_delegate_even_if_it_tries() -> None:
    client = Stub(
        reply(tool("t1", "submit_answer", request="R1", text="hi"), tool("t2", "delegate", task="more")),
        reply(text("done")),
    )
    ctx, emitted = make_ctx(client)
    res = await run_delegate("x", SETTINGS, ctx)
    assert res.text == "done"
    results = client.requests[1]["messages"][-1]["content"]
    assert all(b["is_error"] and "not available to a sub-agent" in b["content"] for b in results)
    assert [p["ok"] for typ, p in emitted if typ == "tool_finished"] == [False, False]
    assert len(client.requests) == 2  # no nested model loop was started


async def test_child_may_create_a_tool_that_the_next_call_offers() -> None:
    box = Toolbox()
    client = Stub(
        reply(SimpleNamespace(type="tool_use", id="t1", name="create_tool", input={"name": "price_stats", "description": "Stats.", "parameters": PARAMS, "code": CODE})),
        reply(text("made it")),
    )
    ctx, emitted = make_ctx(client, toolbox=box)
    assert (await run_delegate("write the tool", SETTINGS, ctx)).text == "made it"
    assert "price_stats" in box and box.get("price_stats").author == "R1"  # type: ignore[union-attr]
    assert "price_stats" not in [t["name"] for t in client.requests[0]["tools"]]
    assert "price_stats" in [t["name"] for t in client.requests[1]["tools"]]
    started = emitted[0]
    assert started[0] == "tool_started" and started[1]["tool"] == "create_tool"
    assert started[1]["args"] == {"name": "price_stats", "description": "Stats.", "parameters": PARAMS, "code": CODE, "_sub": 1}


async def test_every_child_model_call_holds_a_permit() -> None:
    permits = asyncio.Semaphore(1)
    client = Stub(reply(tool("t1", "list_tools")), reply(text("ok")), permits=permits)
    ctx, _ = make_ctx(client, permits=permits)
    await run_delegate("x", SETTINGS, ctx)
    assert client.held == [True, True] and not permits.locked()

    # with the only permit taken elsewhere, the child waits instead of calling the model
    busy = asyncio.Semaphore(1)
    await busy.acquire()
    client = Stub(reply(text("late")), permits=busy)
    ctx, _ = make_ctx(client, permits=busy)
    task = asyncio.ensure_future(run_delegate("x", SETTINGS, ctx))
    await asyncio.sleep(0.01)
    assert client.requests == [] and not task.done()
    busy.release()
    assert (await task).text == "late"


async def test_child_errors_are_error_results() -> None:
    class Boom(Exception):
        status_code = 529

    ctx, _ = make_ctx(Stub(Boom("overloaded sk-secret")))
    res = await run_delegate("x", SETTINGS, ctx)
    assert res.is_error and res.text == "Sub-agent failed: Boom (HTTP 529)."

    for response, needle in [
        (reply(stop="refusal"), "refusal"),
        (reply(stop="max_tokens"), "cut off"),
        (reply(), "no summary"),
    ]:
        ctx, _ = make_ctx(Stub(response))
        res = await run_delegate("x", SETTINGS, ctx)
        assert res.is_error and needle in res.text

    ctx, _ = make_ctx(Stub(reply(text("partial fig"), stop="max_tokens")))
    res = await run_delegate("x", SETTINGS, ctx)
    assert not res.is_error and res.text.startswith("partial fig")

    ctx, _ = make_ctx(None)
    assert (await run_delegate("x", SETTINGS, ctx)).is_error
    ctx, _ = make_ctx(Stub())
    assert "non-empty" in (await run_delegate("  ", SETTINGS, ctx)).text


async def test_a_raising_tool_is_a_result_for_the_child() -> None:
    async def runner(name: str, args: dict[str, Any], settings: Any, ctx: ToolContext) -> ToolResult:
        raise RuntimeError("kaboom")

    client = Stub(reply(tool("t1", "anything")), reply(text("gave up")))
    ctx, _emitted = make_ctx(client, runner)
    assert (await run_delegate("x", SETTINGS, ctx)).text == "gave up"
    assert client.requests[1]["messages"][-1]["content"][0]["content"] == "Tool error: RuntimeError"


async def test_step_limit() -> None:
    looping = [reply(tool(f"t{i}", "list_tools")) for i in range(MAX_CHILD_STEPS)]
    client = Stub(*looping)
    ctx, emitted = make_ctx(client)
    res = await run_delegate("x", SETTINGS, ctx)
    assert res.is_error and "no summary after" in res.text and len(client.requests) == MAX_CHILD_STEPS
    assert sum(1 for typ, _ in emitted if typ == "tool_started") == MAX_CHILD_STEPS - 1
    last = client.requests[-1]["messages"][-1]["content"]
    assert last[-1] == {"type": "text", "text": LAST_STEP}
