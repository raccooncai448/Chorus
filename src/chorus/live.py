"""Live mode wiring: the startup probe and the factories the server uses (spec 6).

    status = await probe(settings)            # never raises, never logs the key
    if status.available:
        client = make_client(settings)
        classifier = make_classifier(settings, client)      # one per engine; it is stateless
        brain = make_brain(settings, client, toolbox=rt.toolbox)   # one per agent
        tool_runner = run_tool                              # async (name, args, settings, ctx) -> ToolResult

The probe also checks the market-data key with one cheap call and picks the sandbox mode
for agent-written tools; neither can make live mode unavailable.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any

import anthropic

from chorus.agents import massive
from chorus.agents.llm_brain import LLMBrain
from chorus.agents.sandbox import SANDBOX
from chorus.agents.toolbox import Toolbox
from chorus.agents.tools import TOOL_SCHEMAS, run_tool, tool_schemas
from chorus.config import Settings
from chorus.router.llm_classifier import LLMClassifier

__all__ = [
    "TOOL_SCHEMAS", "LiveStatus", "make_brain", "make_classifier", "make_client", "probe", "probe_tools", "run_tool",
]

log = logging.getLogger("chorus.live")
PROBE_TIMEOUT_S = 20.0


@dataclass(frozen=True)
class LiveStatus:
    available: bool
    detail: str
    models: dict[str, str] = field(default_factory=dict)  # model id -> 'ok' or the error
    market_data: str = "none"  # 'massive' | 'none'
    market_data_detail: str = "Not probed."
    sandbox: str = "subprocess"  # 'seatbelt' | 'subprocess': how agent-written tools are confined


def make_client(settings: Settings, **kwargs: Any) -> anthropic.AsyncAnthropic:
    """One shared AsyncAnthropic client. The classifier and brain set their own retries on top."""
    if not settings.ANTHROPIC_API_KEY:
        raise RuntimeError("ANTHROPIC_API_KEY is not set; live mode is unavailable")
    return anthropic.AsyncAnthropic(api_key=settings.ANTHROPIC_API_KEY, **kwargs)


def make_classifier(settings: Settings, client: Any) -> LLMClassifier:
    return LLMClassifier(client, settings.ROUTER_MODEL, timeout_s=settings.ROUTER_TIMEOUT_S)


def make_brain(settings: Settings, client: Any, toolbox: Toolbox | None = None, **kwargs: Any) -> LLMBrain:
    """A fresh brain for one agent. With a `toolbox` (the chat's), the brain offers the built-ins
    plus that toolbox's current tools on every model call. Other keyword arguments pass through."""
    if toolbox is not None and "tools" not in kwargs:
        kwargs["tools"] = lambda: tool_schemas(toolbox)
    return LLMBrain(client, settings.AGENT_MODEL, **kwargs)


async def probe_tools(settings: Settings) -> dict[str, str]:
    """The market-data key (one cheap call) and the sandbox mode. Never raises."""
    try:
        market, detail = await massive.probe(settings)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        market, detail = "none", f"Massive is unavailable: {type(e).__name__}."
    try:
        sandbox = await SANDBOX.ensure_mode()
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        sandbox = "subprocess"
    log.info("market data: %s (%s); tool sandbox: %s", market, detail, sandbox)
    return {"market_data": market, "market_data_detail": detail, "sandbox": sandbox}


def _describe(error: BaseException, key: str | None) -> str:
    """Error class, HTTP status and the API's message, with the key scrubbed in case anything echoes it."""
    status = getattr(error, "status_code", None)
    message = str(getattr(error, "message", "") or error)
    if key:
        message = message.replace(key, "[redacted]")
    message = " ".join(message.split())[:200]
    head = type(error).__name__ + (f" (HTTP {status})" if status is not None else "")
    return f"{head}: {message}" if message else head


async def _probe_model(client: Any, model: str, key: str | None) -> str:
    try:
        await client.messages.create(
            model=model, max_tokens=16, messages=[{"role": "user", "content": "Reply with the word ok."}]
        )
        return "ok"
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - the probe must never take the server down
        return _describe(e, key)


async def probe(settings: Settings, client: Any | None = None) -> LiveStatus:
    """One minimal call per configured model, one to the market-data API, and the sandbox
    self-test. Never raises and never logs a key."""
    key = settings.ANTHROPIC_API_KEY
    extra = await probe_tools(settings)
    if not key:
        return LiveStatus(False, "ANTHROPIC_API_KEY is not set; live mode is unavailable.", **extra)  # type: ignore[arg-type]
    try:
        owned = client is None
        c = client if client is not None else make_client(settings, max_retries=1, timeout=PROBE_TIMEOUT_S)
        models = list(dict.fromkeys([settings.ROUTER_MODEL, settings.AGENT_MODEL]))
        results = await asyncio.gather(*(_probe_model(c, m, key) for m in models))
        if owned:
            await c.close()
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        detail = f"Live mode unavailable: {_describe(e, key)}"
        log.warning(detail)
        return LiveStatus(False, detail, **extra)  # type: ignore[arg-type]
    by_model = dict(zip(models, results))
    failed = [f"{m}: {r}" for m, r in by_model.items() if r != "ok"]
    if failed:
        detail = "Live mode unavailable. " + "; ".join(failed)
        log.warning(detail)
        return LiveStatus(False, detail, by_model, **extra)
    detail = "Live mode available: " + ", ".join(models) + " responded."
    log.info(detail)
    return LiveStatus(True, detail, by_model, **extra)
