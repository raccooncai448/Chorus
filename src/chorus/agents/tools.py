"""Agent tools (spec 6.3): Anthropic tool schemas and the engine's injected tool runner.

`run_tool(name, args, settings)` never raises for bad model input: every problem comes back
as an error ToolResult the model can read and relay. Latency is simulated with asyncio.sleep
so it works on the virtual clock.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from chorus.agents.brain import ToolResult
from chorus.agents.market_data import ASSETS, MarketData, UnknownAsset, iso_day, normalize_asset

SUBMIT_TOOL = "submit_answer"
MAX_ROWS = 30
PRICE_LATENCY_S = 0.4
FUNDING_LATENCY_PER_DAY_S = 0.15
OPEN_INTEREST_LATENCY_S = 0.6

_ASSET_PROP = {"type": "string", "description": "Ticker symbol. Supported: " + ", ".join(ASSETS) + "."}


def _schema(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "get_price",
        "description": "Current spot price of one asset in USD. Fast.",
        "strict": True,
        "input_schema": _schema({"asset": _ASSET_PROP}),
    },
    {
        "name": "get_funding_rates",
        "description": (
            "Perpetual funding rates for one asset over the last `days` days (ending today). Returns the "
            "mean, min, max and latest rate in percent and at most 30 rows; a longer series is returned as "
            "evenly sized buckets. Slower the more days you ask for, so request only the window you need."
        ),
        "strict": True,
        "input_schema": _schema(
            {
                "asset": _ASSET_PROP,
                "days": {"type": "integer", "description": "Window length in days, from 1 to 90."},
                "granularity": {
                    "type": "string",
                    "enum": ["daily", "hourly"],
                    "description": "daily: one rate per day (the day's mean). hourly: one rate per hour.",
                },
            }
        ),
    },
    {
        "name": "get_open_interest",
        "description": "Current open interest of one asset's perpetual futures in USD, and its 24 h change in percent.",
        "strict": True,
        "input_schema": _schema({"asset": _ASSET_PROP}),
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

TOOL_NAMES: tuple[str, ...] = tuple(t["name"] for t in TOOL_SCHEMAS)


def _ok(payload: dict[str, Any]) -> ToolResult:
    return ToolResult(text=json.dumps(payload, separators=(",", ":")), is_error=False)


def _err(text: str) -> ToolResult:
    return ToolResult(text=text, is_error=True)


def _bucket(rows: list[tuple[str, float]], limit: int = MAX_ROWS) -> list[dict[str, Any]]:
    """At most `limit` rows. A longer series becomes `limit` contiguous buckets, each the mean of its rows."""
    if len(rows) <= limit:
        return [{"t": t, "rate_pct": r} for t, r in rows]
    out: list[dict[str, Any]] = []
    n = len(rows)
    for i in range(limit):
        chunk = rows[i * n // limit : (i + 1) * n // limit]
        mean = round(sum(r for _, r in chunk) / len(chunk), 6)
        out.append({"from": chunk[0][0], "to": chunk[-1][0], "rate_pct": mean})
    return out


async def _sleep(seconds: float, settings: Any) -> None:
    delay = seconds * float(getattr(settings, "TOOL_LATENCY_SCALE", 1.0))
    if delay > 0:
        await asyncio.sleep(delay)


async def run_tool(name: str, args: dict[str, Any], settings: Any, market: MarketData | None = None) -> ToolResult:
    """Execute one tool call. `settings` supplies TOOL_LATENCY_SCALE."""
    md = market or MarketData()
    tool = str(name).strip().lower()
    if not isinstance(args, dict):
        return _err("Tool arguments must be a JSON object.")
    try:
        if tool == "noop":  # MockBrain's scripted step; not scaled (spec 6.4)
            seconds = float(args.get("seconds", 0))
            if seconds > 0:
                await asyncio.sleep(seconds)
            return ToolResult(text="", is_error=False)
        if tool == SUBMIT_TOOL:
            return _err("submit_answer is handled by the harness; call it on its own, after the other tools return.")
        if tool not in TOOL_NAMES:
            return _err(f"Unknown tool {name!r}. Available tools: {', '.join(TOOL_NAMES)}.")
        if "asset" not in args:
            return _err("Missing required argument: asset.")
        asset = normalize_asset(args["asset"])

        if tool == "get_price":
            await _sleep(PRICE_LATENCY_S, settings)
            return _ok({"asset": asset, "price_usd": md.price(asset), "as_of": iso_day(md.today)})

        if tool == "get_open_interest":
            await _sleep(OPEN_INTEREST_LATENCY_S, settings)
            oi, change = md.open_interest(asset)
            return _ok({"asset": asset, "open_interest_usd": oi, "change_24h_pct": change, "as_of": iso_day(md.today)})

        # get_funding_rates
        raw_days = args.get("days", 7)
        if isinstance(raw_days, bool) or not isinstance(raw_days, (int, float)) or int(raw_days) != raw_days:
            return _err("days must be a whole number from 1 to 90.")
        days = int(raw_days)
        if not 1 <= days <= 90:
            return _err("days must be from 1 to 90.")
        granularity = str(args.get("granularity", "daily")).strip().lower()
        if granularity not in ("daily", "hourly"):
            return _err("granularity must be 'daily' or 'hourly'.")
        await _sleep(FUNDING_LATENCY_PER_DAY_S * days, settings)
        series = md.funding_rows(asset, days, granularity)
        labelled = [
            (iso_day(r.day) if r.hour is None else f"{iso_day(r.day)}T{r.hour:02d}:00", r.rate_pct) for r in series
        ]
        rates = [r for _, r in labelled]
        return _ok(
            {
                "asset": asset,
                "days": days,
                "granularity": granularity,
                "unit": "percent per hour",
                "points": len(rates),
                "mean": round(sum(rates) / len(rates), 6),
                "min": min(rates),
                "max": max(rates),
                "latest": rates[-1],
                "rows": _bucket(labelled),
            }
        )
    except UnknownAsset as e:
        return _err(str(e))
    except (TypeError, ValueError) as e:
        return _err(f"Bad arguments for {tool}: {e}")
