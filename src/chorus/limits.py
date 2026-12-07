"""Work slots: at most MAX_ACTIVE_THREADS_PER_CHAT threads being worked per chat (spec 5.6)."""
from __future__ import annotations

import asyncio


class WorkSlots:
    def __init__(self, capacity: int) -> None:
        self.capacity = max(1, int(capacity))
        self.holders: list[str] = []
        self.waiters: list[tuple[str, asyncio.Future[None]]] = []

    def holds(self, thread_id: str) -> bool:
        return thread_id in self.holders

    async def acquire(self, thread_id: str) -> None:
        """Returns at once if the thread already holds a slot; FIFO among waiters."""
        if thread_id in self.holders:
            return
        if len(self.holders) < self.capacity and not self.waiters:
            self.holders.append(thread_id)
            return
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        entry = (thread_id, fut)
        self.waiters.append(entry)
        try:
            await fut
        except asyncio.CancelledError:
            if entry in self.waiters:
                self.waiters.remove(entry)
            elif fut.done() and not fut.cancelled():
                self.release(thread_id)  # granted just as we were cancelled
            raise

    def release(self, thread_id: str) -> None:
        """No-op if not held; grants the slot to the next waiter."""
        if thread_id not in self.holders:
            return
        self.holders.remove(thread_id)
        self._grant()

    def forget_waiter(self, thread_id: str) -> None:
        for entry in [w for w in self.waiters if w[0] == thread_id]:
            self.waiters.remove(entry)
            if not entry[1].done():
                entry[1].cancel()

    def _grant(self) -> None:
        while self.waiters and len(self.holders) < self.capacity:
            thread_id, fut = self.waiters.pop(0)
            if fut.done():
                continue
            if thread_id not in self.holders:
                self.holders.append(thread_id)
            fut.set_result(None)
