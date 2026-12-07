"""EventStore: the one way state changes (spec 3, 4.1).

`emit` applies the event to in-memory state with the pure reducer, persists it to
SQLite and fans it out to subscribers. Inside `batch()` each emit applies to memory at
once, the SQLite writes commit as one transaction when the outermost batch exits, and
subscribers are notified after the commit. `@atomic` marks the synchronous blocks the
design's correctness rests on.
"""
from __future__ import annotations

import functools
import inspect
import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any, TypeVar

from chorus import events as ev
from chorus.state import ChatState, apply

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  eid      INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id  TEXT NOT NULL,
  t        REAL NOT NULL,
  ts       TEXT NOT NULL,
  type     TEXT NOT NULL,
  actor    TEXT NOT NULL,
  payload  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_chat ON events(chat_id, eid);
"""

Subscriber = Callable[[Any], None]
F = TypeVar("F", bound=Callable[..., Any])

#: Every function decorated with @atomic, for the AST test.
ATOMIC_FUNCTIONS: list[Callable[..., Any]] = []


def atomic(fn: F) -> F:
    """Mark a synchronous state-changing block. Raises at decoration time for a coroutine
    function. The call runs inside `store.batch()`, where the store is found on the first
    argument (`self.store`, or the argument itself if it is an EventStore)."""
    if inspect.iscoroutinefunction(fn) or inspect.isasyncgenfunction(fn):
        raise TypeError(f"@atomic function {fn.__qualname__} must not be async")

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        owner = args[0]
        store = owner if isinstance(owner, EventStore) else owner.store
        with store.batch():
            return fn(*args, **kwargs)

    ATOMIC_FUNCTIONS.append(fn)
    return wrapper  # type: ignore[return-value]


def _wall() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class EventStore:
    def __init__(
        self,
        db_path: str = ":memory:",
        clock: Callable[[], float] | None = None,
        wall: Callable[[], str] | None = None,
    ) -> None:
        if db_path != ":memory:":
            parent = os.path.dirname(db_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
        self.db_path = db_path
        self.db = sqlite3.connect(db_path)
        self.db.executescript(SCHEMA)
        self.db.commit()
        self.clock: Callable[[], float] = clock or (lambda: 0.0)
        self.wall = wall or _wall
        self.states: dict[str, ChatState] = {}
        row = self.db.execute("SELECT COALESCE(MAX(eid), 0), COALESCE(MAX(t), 0.0) FROM events").fetchone()
        self._next_eid: int = int(row[0]) + 1
        self._last_t: float = float(row[1])
        self._depth = 0
        self._pending: list[Any] = []
        self._pending_rows: list[tuple[Any, ...]] = []
        self._notifying = False
        self._subs: list[tuple[str | None, Subscriber]] = []

    # ---- state ----

    def state(self, chat_id: str) -> ChatState:
        st = self.states.get(chat_id)
        if st is None:
            st = self.states[chat_id] = ChatState(chat_id=chat_id)
        return st

    def max_t(self) -> float:
        return self._last_t

    # ---- writing ----

    def emit(self, event: Any) -> Any:
        """Stamp eid, t and ts; apply; persist; fan out. Returns the event."""
        if self._notifying:
            raise RuntimeError("a subscriber must not emit")
        with self.batch():
            event.eid = self._next_eid
            self._next_eid += 1
            self._last_t = max(self._last_t, round(self.clock(), 6))
            event.t = self._last_t
            event.ts = self.wall()
            apply(self.state(event.chat_id), event)  # may normalise the payload rows in place
            self._pending.append(event)
            self._pending_rows.append(
                (event.eid, event.chat_id, event.t, event.ts, event.type, event.actor, event.payload.model_dump_json())
            )
        return event

    @contextmanager
    def batch(self) -> Iterator[None]:
        self._depth += 1
        try:
            yield
        finally:
            self._depth -= 1
            if self._depth == 0:
                self._commit()

    def _commit(self) -> None:
        if not self._pending:
            return
        pending, rows = self._pending, self._pending_rows
        self._pending, self._pending_rows = [], []
        with self.db:
            self.db.executemany(
                "INSERT INTO events (eid, chat_id, t, ts, type, actor, payload) VALUES (?,?,?,?,?,?,?)", rows
            )
        self._notifying = True
        try:
            for e in pending:
                for chat_id, cb in list(self._subs):
                    if chat_id is None or chat_id == e.chat_id:
                        cb(e)
        finally:
            self._notifying = False

    # ---- reading ----

    def subscribe(self, callback: Subscriber, chat_id: str | None = None) -> Callable[[], None]:
        """Register a synchronous callback, called after each commit with each event. It may
        only do cheap, non-emitting work such as queue.put_nowait. Returns an unsubscribe."""
        entry = (chat_id, callback)
        self._subs.append(entry)

        def unsubscribe() -> None:
            if entry in self._subs:
                self._subs.remove(entry)

        return unsubscribe

    def rows(self, chat_id: str | None = None, since: int = 0) -> list[dict[str, Any]]:
        """Persisted events as wire-format dicts, eid > since."""
        if chat_id is None:
            cur = self.db.execute(
                "SELECT eid, chat_id, t, ts, type, actor, payload FROM events WHERE eid > ? ORDER BY eid", (since,)
            )
        else:
            cur = self.db.execute(
                "SELECT eid, chat_id, t, ts, type, actor, payload FROM events WHERE chat_id = ? AND eid > ? "
                "ORDER BY eid",
                (chat_id, since),
            )
        return [
            {"eid": r[0], "chat_id": r[1], "t": r[2], "ts": r[3], "type": r[4], "actor": r[5], "payload": json.loads(r[6])}
            for r in cur.fetchall()
        ]

    def events(self, chat_id: str | None = None, since: int = 0) -> list[Any]:
        return [ev.parse(r) for r in self.rows(chat_id, since)]

    def rebuild(self) -> dict[str, ChatState]:
        """Replace in-memory state with the fold of everything in the database."""
        self.states = {}
        for e in self.events():
            apply(self.state(e.chat_id), e)
        return self.states

    def close(self) -> None:
        self.db.close()
