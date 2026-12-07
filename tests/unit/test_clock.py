"""VirtualTimeLoop (spec 8.1): the clock jumps to the next timer; nothing really waits."""
from __future__ import annotations

import asyncio
import time

import pytest

from chorus.clock import Clock, VirtualTimeLoop, run_virtual


def test_sleep_jumps_instead_of_waiting():
    async def main():
        loop = asyncio.get_running_loop()
        assert isinstance(loop, VirtualTimeLoop)
        t0 = loop.time()
        await asyncio.sleep(3600.0)
        return loop.time() - t0

    wall = time.perf_counter()
    assert run_virtual(main()) == 3600.0
    assert time.perf_counter() - wall < 1.0


def test_timers_fire_in_time_order_at_exact_times():
    async def main():
        loop = asyncio.get_running_loop()
        out = []

        async def at(d, name):
            await asyncio.sleep(d)
            out.append((name, loop.time()))

        await asyncio.gather(at(4.6, "b"), at(0.1, "a"), at(14.1, "d"), at(9.2, "c"))
        return out

    assert run_virtual(main()) == [("a", 0.1), ("b", 4.6), ("c", 9.2), ("d", 14.1)]


def test_wait_for_times_out_in_virtual_time():
    async def main():
        loop = asyncio.get_running_loop()
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.Event().wait(), 120.0)
        return loop.time()

    assert run_virtual(main()) == 120.0


def test_deadlock_is_reported():
    async def main():
        await asyncio.Event().wait()  # nothing will ever set it and no timer is pending

    with pytest.raises(RuntimeError, match="simulation deadlock"):
        run_virtual(main())


def test_clock_offset_and_origin():
    async def main():
        await asyncio.sleep(5.0)
        clock = Clock(asyncio.get_running_loop(), offset=100.0)
        await asyncio.sleep(2.5)
        return clock.now()

    assert run_virtual(main()) == 102.5
