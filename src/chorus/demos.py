"""Scripted live traces: people's messages posted into a live chat on a fixed schedule, so
Chorus's behaviour can be watched (and checked) without anybody typing.

A trace is a list of steps. Each step posts one message `at` seconds after the trace's current
anchor. The anchor is the start of the trace, and moves when a step waits for something first:
`wait="settled"` (every request so far has been answered) or `wait="tool"` (an agent-written
tool is running). The chat a trace plays into is locked: only the player posts to it.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import random
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from chorus.agents.tools import BUILTIN_TOOL_NAMES

if TYPE_CHECKING:  # pragma: no cover
    from chorus.engine import ChatRuntime

log = logging.getLogger("chorus.demos")
WAIT_CAP_S = 600.0  # a wait that never comes true is given up on
POLL_S = 0.2
STATUS_EVERY_S = 2.0


@dataclass(frozen=True)
class Step:
    at: float
    sender: str
    text: str
    key: str | None = None
    #: Reply inside the thread of an earlier step (its key).
    reply_to: str | None = None
    #: Wait for this before counting `at`: "settled" or "tool".
    wait: str | None = None


@dataclass(frozen=True)
class Demo:
    name: str
    title: str
    description: str
    steps: tuple[Step, ...]
    overrides: dict[str, Any] = field(default_factory=dict)


def _parallel_steps() -> tuple[Step, ...]:
    rng = random.Random(7)  # the same schedule on every run
    steps = []
    for n in range(1, 6):
        for user in range(1, 11):
            steps.append(
                Step(
                    at=round((n - 1) * 0.2 + rng.uniform(0.0, 0.2), 2),
                    sender=f"Trader {user}",
                    text=(
                        f"@Chorus new, separate request: start a timer for {rng.randint(10, 20)} seconds, "
                        "and when it finishes tell me the UTC time."
                    ),
                )
            )
    steps.sort(key=lambda s: s.at)
    return tuple(steps)


DEMOS: dict[str, Demo] = {
    d.name: d
    for d in (
        Demo(
            "test_basic_preemption",
            "Basic preemption",
            "Alice asks for a long BTC strategy job, then 10 s in redirects it to ETH.",
            (
                Step(
                    0.0, "Alice",
                    "@Chorus spend at least a minute coming up with a good BTC perp trading strategy, and backtest it.",
                    key="ask",
                ),
                Step(
                    10.0, "Alice",
                    "actually, apply the knowledge you've researched so far towards an ETH strategy instead.",
                ),
            ),
        ),
        Demo(
            "test_tool_preemption",
            "Tool preemption",
            "Alice has Chorus run a 1-minute wait, then 10 s into the wait tells it to stop.",
            (
                Step(0.0, "Alice", "@Chorus make a tool call that just waits for 1 minute.", key="ask"),
                Step(
                    10.0, "Alice",
                    "stop it, and tell us how much longer you would have waited if we didn't have tool preemption.",
                    wait="tool",
                ),
            ),
        ),
        Demo(
            "test_parallel",
            "Parallel agents",
            "10 traders send 5 timer requests each within about a second; 50 agents should run side by side.",
            _parallel_steps(),
            overrides={"MAX_ACTIVE_THREADS_PER_CHAT": 64, "MAX_CONCURRENT_LLM": 16},
        ),
        Demo(
            "test_agent_communication",
            "Agents reading each other's work",
            "Two unrelated threads, then a third person asks Chorus to connect and compare them.",
            (
                Step(0.0, "Alice", "@Chorus how has NVDA done over the last 30 days? Return, volatility and max drawdown."),
                Step(1.0, "Bob", "@Chorus what's the latest news on TSLA? Give me the three main stories."),
                Step(
                    3.0, "Carol",
                    "@Chorus connect the two threads above, Alice's NVDA one and Bob's TSLA one: compare and "
                    "contrast what you found in each.",
                    wait="settled",
                ),
            ),
        ),
        Demo(
            "test_non_thread",
            "Follow-up from outside the thread",
            "A long exchange happens in one thread; then someone else asks a related question in the channel.",
            (
                Step(0.0, "Alice", "@Chorus how deep was ETH's worst drawdown over the last 90 days, and when did it bottom?", key="root"),
                Step(2.0, "Alice", "and how long did it take to get from the peak to that bottom?", reply_to="root", wait="settled"),
                Step(2.0, "Bob", "can you put that next to BTC's worst drawdown over the same 90 days?", reply_to="root", wait="settled"),
                Step(2.0, "Alice", "which of the two has recovered more of its drawdown since the bottom?", reply_to="root", wait="settled"),
                Step(
                    3.0, "Dave",
                    "@Chorus on that ETH and BTC drawdown analysis you did for Alice and Bob, can you add SOL to it?",
                    wait="settled",
                ),
            ),
        ),
    )
}


def settled(rt: ChatRuntime) -> bool:
    """Every posted message is routed and no request is waiting for an answer."""
    state = rt.state
    people = [m.seq for m in state.messages.values() if not m.is_agent]
    if people and state.routed_seq < max(people):
        return False
    return all(r.status != "active" or r.settled for r in state.requests.values())


def tool_running(rt: ChatRuntime) -> bool:
    """An agent-written tool is running right now."""
    return any(a.live and a.phase == "tool" and (a.current_tool or "") not in BUILTIN_TOOL_NAMES
               for a in rt.state.agents.values())


class DemoPlayer:
    def __init__(self, rt: ChatRuntime, demo: Demo) -> None:
        self.rt = rt
        self.demo = demo
        self.step = 0
        self.status = "playing"
        self.task: asyncio.Task[None] | None = None
        self._beacon: asyncio.Task[None] | None = None

    def start(self) -> None:
        loop = asyncio.get_running_loop()
        self.task = loop.create_task(self._run())
        self._beacon = loop.create_task(self._announce_forever())

    def cancel(self) -> None:
        for t in (self.task, self._beacon):
            if t is not None:
                t.cancel()

    def frame(self) -> dict[str, Any]:
        return {"type": "demo", "name": self.demo.name, "status": self.status, "step": self.step,
                "steps": len(self.demo.steps)}

    def announce(self) -> None:
        self.rt.engine.broadcast(self.rt.chat_id, self.frame())

    async def _announce_forever(self) -> None:
        # Frames are not stored, so a viewer that connects late learns the status from the next one.
        with contextlib.suppress(asyncio.CancelledError):
            while self._alive():
                self.announce()
                await asyncio.sleep(STATUS_EVERY_S)

    async def _until(self, cond: Any) -> None:
        loop = asyncio.get_running_loop()
        end = loop.time() + WAIT_CAP_S
        while not cond(self.rt) and loop.time() < end:
            await asyncio.sleep(POLL_S)

    def _alive(self) -> bool:
        return self.rt.engine.chats.get(self.rt.chat_id) is self.rt

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        seqs: dict[str, int] = {}
        anchor = loop.time()
        try:
            for step in self.demo.steps:
                if step.wait is not None:
                    await self._until(settled if step.wait == "settled" else tool_running)
                    anchor = loop.time()
                await asyncio.sleep(max(0.0, anchor + step.at - loop.time()))
                if not self._alive():
                    return
                msg = self.rt.post_message(step.sender, step.text, seqs.get(step.reply_to or ""))
                if step.key:
                    seqs[step.key] = msg.seq
                self.step += 1
                self.announce()
            await asyncio.sleep(1.0)
            await self._until(settled)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("trace %s stopped on an error", self.demo.name)
        finally:
            self.status = "finished"
            if self._alive():
                self.announce()  # the beacon keeps repeating "finished" until the chat is closed
