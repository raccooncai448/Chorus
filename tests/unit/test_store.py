"""EventStore: emit, batch, subscribers, rebuild, and @atomic with its AST test (spec 3)."""
from __future__ import annotations

import ast
import inspect
import sqlite3
import textwrap

import pytest

from chorus import events as ev
from chorus.state import Message
from chorus.store import ATOMIC_FUNCTIONS, EventStore, atomic


def logged(store, seq, chat="c"):
    m = Message(chat_id=chat, seq=seq, sender="Alice", text=f"m{seq}")
    return store.emit(ev.make("message_logged", "ingest", chat, message=m))


def test_emit_stamps_applies_persists_and_fans_out():
    now = [1.23456789]
    store = EventStore(":memory:", clock=lambda: now[0], wall=lambda: "WALL")
    seen = []
    store.subscribe(seen.append)
    e = logged(store, 1)
    assert (e.eid, e.t, e.ts) == (1, 1.234568, "WALL")  # t rounded to 6 places
    assert store.state("c").messages[1].t == 1.234568
    assert seen == [e]
    rows = store.rows("c")
    assert rows[0]["type"] == "message_logged" and rows[0]["payload"]["message"]["t"] == 1.234568
    assert ev.parse(rows[0]).model_dump() == e.model_dump()


def test_t_never_decreases():
    now = [5.0]
    store = EventStore(":memory:", clock=lambda: now[0])
    logged(store, 1)
    now[0] = 4.0
    assert logged(store, 2).t == 5.0


def test_batch_applies_at_once_commits_once_and_notifies_after():
    store = EventStore(":memory:")
    seen = []
    store.subscribe(lambda e: seen.append((e.eid, len(store.rows()))))
    with store.batch():
        logged(store, 1)
        assert store.state("c").next_seq == 2  # memory is updated inside the block
        with store.batch():  # batches nest
            logged(store, 2)
        assert seen == [] and store.rows() == []  # nothing committed or notified yet
    assert seen == [(1, 2), (2, 2)]  # notified after the commit, in order
    assert [r["eid"] for r in store.rows()] == [1, 2]


def test_batch_commits_what_was_emitted_before_an_exception():
    store = EventStore(":memory:")
    with pytest.raises(ZeroDivisionError), store.batch():
        logged(store, 1)
        1 / 0  # noqa: B018
    assert len(store.rows()) == 1 and store.state("c").next_seq == 2


def test_a_subscriber_that_emits_raises():
    store = EventStore(":memory:")
    store.subscribe(lambda e: logged(store, 99))
    with pytest.raises(RuntimeError, match="must not emit"):
        logged(store, 1)
    assert len(store.rows()) == 1


def test_subscribe_by_chat_and_unsubscribe():
    store = EventStore(":memory:")
    c, d = [], []
    stop = store.subscribe(c.append, "c")
    store.subscribe(d.append, "d")
    logged(store, 1, "c")
    logged(store, 1, "d")
    stop()
    logged(store, 2, "c")
    assert [e.eid for e in c] == [1] and [e.eid for e in d] == [2]
    assert [r["eid"] for r in store.rows("c")] == [1, 3]
    assert [r["eid"] for r in store.rows("c", since=1)] == [3]
    assert [r["eid"] for r in store.rows(since=1)] == [2, 3]


def test_file_database_rebuild_and_restart(tmp_path):
    path = str(tmp_path / "sub" / "chorus.db")
    store = EventStore(path, clock=lambda: 7.5)
    logged(store, 1)
    logged(store, 2)
    snapshot = store.state("c").model_dump()
    store.close()

    again = EventStore(path)
    assert again.max_t() == 7.5
    assert again.rebuild()["c"].model_dump() == snapshot
    assert logged(again, 3).eid == 3  # event ids continue
    assert logged(again, 4).t == 7.5  # and t does not go back
    cols = [r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(events)")]
    assert cols == ["eid", "chat_id", "t", "ts", "type", "actor", "payload"]
    again.close()


# ---- @atomic ----


def test_atomic_rejects_coroutine_functions():
    with pytest.raises(TypeError, match="must not be async"):

        @atomic
        async def bad(self):  # pragma: no cover
            pass


def test_atomic_runs_inside_a_batch():
    class Thing:
        def __init__(self):
            self.store = EventStore(":memory:")
            self.seen = []
            self.store.subscribe(self.seen.append)

        @atomic
        def two(self):
            logged(self.store, 1)
            self.inner()
            return len(self.seen)

        @atomic
        def inner(self):
            logged(self.store, 2)

    t = Thing()
    assert t.two() == 0  # no subscriber ran inside the block
    assert len(t.seen) == 2


def test_atomic_functions_contain_no_await():
    """Walk the AST of every @atomic function; fail on Await, AsyncFor, AsyncWith."""
    import chorus.agents.harness
    import chorus.engine
    import chorus.ingest
    import chorus.router.router
    import chorus.sequencer
    import chorus.supervisor  # noqa: F401

    names = {f.__qualname__ for f in ATOMIC_FUNCTIONS}
    for required in (
        "post_message", "Router.apply", "Sequencer._gate_and_post", "Agent.try_retire",
        "Supervisor.on_agent_exit", "Supervisor.fail", "Supervisor.check_deadlines", "Supervisor.recover",
    ):
        assert required in names, f"{required} is not @atomic"
    for fn in ATOMIC_FUNCTIONS:
        if fn.__module__.startswith("tests."):
            continue
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
        bad = [n for n in ast.walk(tree) if isinstance(n, (ast.Await, ast.AsyncFor, ast.AsyncWith, ast.AsyncFunctionDef))]
        assert not bad, f"{fn.__qualname__} awaits inside an atomic block"
        assert not inspect.iscoroutinefunction(fn)


def test_the_ast_check_would_catch_an_await():
    src = "def f(self):\n    x = 1\n    await g()\n"
    assert any(isinstance(n, ast.Await) for n in ast.walk(ast.parse(src)))
