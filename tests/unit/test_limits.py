"""WorkSlots (spec 5.6)."""
from __future__ import annotations

import asyncio

from chorus.limits import WorkSlots


async def test_acquire_is_idempotent_and_fifo():
    s = WorkSlots(2)
    await s.acquire("a")
    await s.acquire("a")
    await s.acquire("b")
    assert s.holders == ["a", "b"]
    order = []

    async def want(name):
        await s.acquire(name)
        order.append(name)

    tasks = [asyncio.create_task(want(n)) for n in ("c", "d", "e")]
    await asyncio.sleep(0)
    assert [w[0] for w in s.waiters] == ["c", "d", "e"] and order == []
    s.release("zzz")  # not held: no-op
    s.release("a")
    await asyncio.sleep(0)
    assert order == ["c"] and s.holders == ["b", "c"]
    s.release("b")
    s.release("c")
    await asyncio.gather(*tasks)
    assert order == ["c", "d", "e"] and s.holders == ["d", "e"] and s.waiters == []


async def test_a_free_slot_does_not_jump_the_queue():
    s = WorkSlots(1)
    await s.acquire("a")
    t = asyncio.create_task(s.acquire("b"))
    await asyncio.sleep(0)
    s.release("a")  # granted to b at once, before b's task has run
    assert s.holders == ["b"]
    late = asyncio.create_task(s.acquire("c"))
    await asyncio.sleep(0)
    assert s.holders == ["b"] and not late.done()
    late.cancel()
    await asyncio.gather(t, late, return_exceptions=True)
    assert s.waiters == []


async def test_cancel_while_waiting_removes_the_waiter():
    s = WorkSlots(1)
    await s.acquire("a")
    t = asyncio.create_task(s.acquire("b"))
    await asyncio.sleep(0)
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    assert s.waiters == [] and s.holders == ["a"]
    s.release("a")
    assert s.holders == []


async def test_cancel_just_after_the_grant_releases_the_slot():
    s = WorkSlots(1)
    await s.acquire("a")
    t = asyncio.create_task(s.acquire("b"))
    c = asyncio.create_task(s.acquire("c"))
    await asyncio.sleep(0)
    s.release("a")  # b's future is resolved...
    t.cancel()  # ...and b is cancelled before it resumes
    await asyncio.gather(t, return_exceptions=True)
    await c
    assert s.holders == ["c"] and s.waiters == []


async def test_forget_waiter():
    s = WorkSlots(1)
    await s.acquire("a")
    t = asyncio.create_task(s.acquire("b"))
    await asyncio.sleep(0)
    s.forget_waiter("b")
    assert s.waiters == []
    await asyncio.gather(t, return_exceptions=True)
    assert t.cancelled()
    s.release("a")
    assert s.holders == []
