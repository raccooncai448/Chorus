"""Virtual time for the simulator, and the engine clock (spec 8.1, 4.1)."""
from __future__ import annotations

import asyncio
from typing import Any


class VirtualTimeLoop(asyncio.SelectorEventLoop):
    """An event loop whose clock jumps to the next timer instead of waiting.

    Relies on two asyncio internals (checked on CPython 3.11 to 3.13): `_selector.select`
    is called once per loop iteration with the time to the next timer, and `_scheduled` is
    the timer heap. `tests/unit/test_clock.py` fails loudly if either stops holding."""

    def __init__(self) -> None:
        super().__init__()
        self._vt = 0.0
        selector: Any = self._selector  # type: ignore[attr-defined]
        real_select = selector.select

        def select(timeout: float | None = None) -> Any:
            if timeout is None:
                raise RuntimeError("simulation deadlock: nothing scheduled")
            if timeout > 0:
                # Jump straight to the next timer; avoids accumulating float error.
                scheduled = self._scheduled  # type: ignore[attr-defined]
                self._vt = max(self._vt, scheduled[0]._when) if scheduled else self._vt + timeout
            return real_select(0)

        selector.select = select

    def time(self) -> float:
        return self._vt


class Clock:
    """Engine time: `loop.time() - origin + offset`, in seconds. `offset` is the largest t
    already in the database at startup, so t never decreases across a restart."""

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None, offset: float = 0.0) -> None:
        self.loop = loop or asyncio.get_event_loop()
        self.origin = self.loop.time()
        self.offset = offset

    def now(self) -> float:
        return self.loop.time() - self.origin + self.offset


def run_virtual(coro: Any) -> Any:
    """Run a coroutine to completion on a fresh VirtualTimeLoop."""
    loop = VirtualTimeLoop()
    try:
        return loop.run_until_complete(coro)
    finally:
        try:
            pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        finally:
            loop.close()
