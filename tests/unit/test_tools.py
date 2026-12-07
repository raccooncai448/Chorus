import asyncio
import json
import re
from types import SimpleNamespace
from typing import Any

import pytest

from chorus.agents import tools
from chorus.agents.market_data import MarketData
from chorus.agents.tools import SUBMIT_TOOL, TOOL_SCHEMAS, run_tool

SETTINGS = SimpleNamespace(TOOL_LATENCY_SCALE=0.0)


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the simulated latency instead of waiting for it."""
    seen: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        seen.append(seconds)

    monkeypatch.setattr(tools.asyncio, "sleep", fake_sleep)
    return seen


def test_schemas_are_valid_strict_tools() -> None:
    names = [t["name"] for t in TOOL_SCHEMAS]
    assert names == ["get_price", "get_funding_rates", "get_open_interest", SUBMIT_TOOL]
    for t in TOOL_SCHEMAS:
        schema = t["input_schema"]
        assert t["strict"] is True and t["description"]
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        assert schema["required"] == list(schema["properties"])
    submit = TOOL_SCHEMAS[-1]["input_schema"]["properties"]
    assert list(submit) == ["request", "text"]
    funding = TOOL_SCHEMAS[1]["input_schema"]["properties"]
    assert funding["granularity"]["enum"] == ["daily", "hourly"]


async def test_get_price(sleeps: list[float]) -> None:
    res = await run_tool("get_price", {"asset": "btc"}, SimpleNamespace(TOOL_LATENCY_SCALE=1.0))
    assert not res.is_error
    assert json.loads(res.text) == {"asset": "BTC", "price_usd": MarketData().price("BTC"), "as_of": "2026-01-01"}
    assert sleeps == [0.4]


async def test_get_open_interest(sleeps: list[float]) -> None:
    res = await run_tool("get_open_interest", {"asset": "SOL"}, SimpleNamespace(TOOL_LATENCY_SCALE=2.0))
    data = json.loads(res.text)
    oi, change = MarketData().open_interest("SOL")
    assert (data["open_interest_usd"], data["change_24h_pct"]) == (oi, change)
    assert sleeps == [1.2]


@pytest.mark.parametrize(
    ("days", "granularity", "points", "rows"),
    [(7, "daily", 7, 7), (30, "daily", 30, 30), (90, "daily", 90, 30), (1, "hourly", 24, 24), (30, "hourly", 720, 30)],
)
async def test_get_funding_rates(sleeps: list[float], days: int, granularity: str, points: int, rows: int) -> None:
    args = {"asset": "ETH", "days": days, "granularity": granularity}
    res = await run_tool("get_funding_rates", args, SimpleNamespace(TOOL_LATENCY_SCALE=1.0))
    assert not res.is_error
    data = json.loads(res.text)
    series = [r.rate_pct for r in MarketData().funding_rows("ETH", days, granularity)]
    assert data["points"] == points and len(data["rows"]) == rows <= 30
    assert data["min"] == min(series) and data["max"] == max(series) and data["latest"] == series[-1]
    assert data["mean"] == pytest.approx(sum(series) / len(series), abs=1e-6)
    assert sleeps == [pytest.approx(0.15 * days)]
    # bucketed rows still cover the whole series and preserve its mean
    if points > 30:
        assert data["rows"][0]["from"] < data["rows"][-1]["to"]
        assert sum(r["rate_pct"] for r in data["rows"]) / 30 == pytest.approx(data["mean"], abs=1e-5)


async def test_latency_scale_zero_does_not_sleep(sleeps: list[float]) -> None:
    await run_tool("get_funding_rates", {"asset": "BTC", "days": 90, "granularity": "daily"}, SETTINGS)
    assert sleeps == []


@pytest.mark.parametrize(
    ("name", "args", "needle"),
    [
        ("get_price", {"asset": "XRP"}, "Supported assets: BTC, ETH, SOL, AVAX, DOGE"),
        ("get_open_interest", {"asset": ""}, "Unknown asset"),
        ("get_price", {}, "Missing required argument: asset"),
        ("get_funding_rates", {"asset": "BTC", "days": 0, "granularity": "daily"}, "1 to 90"),
        ("get_funding_rates", {"asset": "BTC", "days": 91, "granularity": "daily"}, "1 to 90"),
        ("get_funding_rates", {"asset": "BTC", "days": "week", "granularity": "daily"}, "whole number"),
        ("get_funding_rates", {"asset": "BTC", "days": 7, "granularity": "weekly"}, "daily"),
        ("get_news", {"asset": "BTC"}, "Unknown tool"),
        (SUBMIT_TOOL, {"request": "R1", "text": "hi"}, "handled by the harness"),
    ],
)
async def test_errors_are_results_not_exceptions(sleeps: list[float], name: str, args: dict[str, Any], needle: str) -> None:
    res = await run_tool(name, args, SETTINGS)
    assert res.is_error and needle in res.text
    assert sleeps == []  # a rejected call costs no latency


async def test_tool_name_is_case_insensitive(sleeps: list[float]) -> None:
    res = await run_tool("Get_Price", {"asset": "ETH"}, SETTINGS)
    assert not res.is_error


async def test_deterministic_and_concurrent(sleeps: list[float]) -> None:
    calls = [run_tool("get_funding_rates", {"asset": a, "days": 14, "granularity": "hourly"}, SETTINGS) for a in ("BTC", "ETH")]
    first = await asyncio.gather(*calls)
    second = await asyncio.gather(
        *[run_tool("get_funding_rates", {"asset": a, "days": 14, "granularity": "hourly"}, SETTINGS) for a in ("BTC", "ETH")]
    )
    assert [r.text for r in first] == [r.text for r in second]
    assert first[0].text != first[1].text


def test_no_blocking_sleep_or_wall_clock_in_sources() -> None:
    import inspect

    from chorus.agents import market_data

    for module in (tools, market_data):
        src = inspect.getsource(module)
        assert not re.search(r"(?<![\w.])time\.(time|sleep|monotonic)\(", src)
        assert not re.search(r"^\s*(import time|from time import)\b", src, re.MULTILINE)
        assert not re.search(r"(?<![\w.])hash\(", src)
        assert "datetime.now" not in src and "date.today" not in src
