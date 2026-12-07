from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from chorus.api.app import create_app
from chorus.config import sim_settings


@pytest.fixture
def traces_dir(tmp_path):
    d = tmp_path / "traces"
    d.mkdir()
    return d


@pytest.fixture
def client(tmp_path, traces_dir) -> Iterator[TestClient]:
    """The real app on an in-memory database: defaults only, no key, no model probe."""
    app = create_app(
        sim_settings(), db_path=":memory:", probe_live=False, static_dir=tmp_path / "no-static",
        traces_dir=traces_dir, ping_s=0.2,
    )
    with TestClient(app) as c:
        yield c


def read_until(ws, stop, limit: int = 5000) -> list[dict]:
    """Collect event frames (pings skipped) until `stop(event)` is true."""
    out: list[dict] = []
    for _ in range(limit):
        e = ws.receive_json()
        if "eid" not in e:
            continue
        out.append(e)
        if stop(e):
            return out
    raise AssertionError("the expected event never arrived")
