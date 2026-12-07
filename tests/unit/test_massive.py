"""The Massive gateway with a stub HTTP client and virtual time: no network, no real sleeping."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from chorus.agents import massive
from chorus.agents.massive import (
    MassiveClient,
    MassiveError,
    RateLimiter,
    bucket_of,
    clean_request,
    scrub,
    ttl_of,
)

KEY = "sk-test-SECRET-123"


class Resp:
    def __init__(self, status: int = 200, body: Any = None, headers: dict[str, str] | None = None, raw: bytes | None = None) -> None:
        self.status_code = status
        self._body = {"status": "OK", "results": [1]} if body is None else body
        self.headers = headers or {}
        self.content = raw if raw is not None else b"{}"

    def json(self) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class Http:
    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, str], dict[str, str]]] = []

    async def get(self, url: str, params: dict[str, str], headers: dict[str, str]) -> Any:
        self.calls.append((url, dict(params), dict(headers)))
        nxt = self.responses.pop(0) if self.responses else Resp()
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt


class Time:
    """A virtual clock: sleep() advances it at once."""

    def __init__(self) -> None:
        self.t = 1000.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


def make(http: Http, time: Time | None = None, **kw: Any) -> tuple[MassiveClient, Time]:
    time = time or Time()
    return MassiveClient(KEY, http=http, clock=time.now, sleep=time.sleep, **kw), time


async def test_url_auth_header_and_params() -> None:
    http = Http()
    client, _ = make(http)
    data = await client.get("/v2/aggs/ticker/X:BTCUSD/range/1/day/2026-01-01/2026-01-31", {"limit": 50000, "adjusted": True, "apiKey": "mine"})
    assert data == {"status": "OK", "results": [1]}
    url, params, headers = http.calls[0]
    assert url == "https://api.massive.com/v2/aggs/ticker/X:BTCUSD/range/1/day/2026-01-01/2026-01-31"
    assert params == {"limit": "50000", "adjusted": "true"}  # a tool cannot supply credentials
    assert headers == {"Authorization": f"Bearer {KEY}"} and KEY not in url


@pytest.mark.parametrize(
    "path, params",
    [
        ("v2/aggs", None), ("https://evil.example/x", None), ("/v2/../secret", None), ("/v2//x", None),
        ("/v2/aggs?apiKey=1", None), ("/v2/a b", None), (42, None), ("/ok", "nope"), ("/ok", {"a": [1]}),
        ("/" + "a" * 400, None),
    ],
)
def test_bad_requests_are_rejected_before_any_call(path: Any, params: Any) -> None:
    with pytest.raises(MassiveError) as e:
        clean_request(path, params)
    assert e.value.kind == "bad_request"


def test_buckets_and_ttls() -> None:
    assert bucket_of("/v2/aggs/ticker/X:BTCUSD/prev", {}) == "crypto"
    assert bucket_of("/v1/indicators/rsi/x", {"ticker": "X:ETHUSD"}) == "crypto"
    assert bucket_of("/v2/aggs/ticker/AAPL/prev", {}) == "default"
    assert ttl_of("/v2/aggs/ticker/X:BTCUSD/prev", "crypto") > ttl_of("/v2/aggs/ticker/AAPL/prev", "default")
    assert ttl_of("/v2/snapshot/locale/us/markets/stocks/tickers/AAPL", "default") <= 30
    assert ttl_of("/v3/reference/tickers", "default") >= 600


async def test_cache_reuses_within_ttl_and_refetches_after() -> None:
    http = Http()
    client, time = make(http)
    for _ in range(3):
        await client.get("/v2/aggs/ticker/AAPL/prev")
    assert len(http.calls) == 1
    await client.get("/v2/aggs/ticker/AAPL/prev", {"adjusted": "true"})  # other params: another entry
    assert len(http.calls) == 2
    time.t += 61
    await client.get("/v2/aggs/ticker/AAPL/prev")
    assert len(http.calls) == 3


async def test_identical_concurrent_calls_share_one_request() -> None:
    gate = asyncio.Event()

    class Slow(Http):
        async def get(self, url: str, params: dict[str, str], headers: dict[str, str]) -> Any:
            self.calls.append((url, params, headers))
            await gate.wait()
            return Resp()

    http = Slow()
    client, _ = make(http)
    tasks = [asyncio.ensure_future(client.get("/v2/aggs/ticker/X:BTCUSD/prev")) for _ in range(5)]
    await asyncio.sleep(0)
    gate.set()
    assert len(await asyncio.gather(*tasks)) == 5 and len(http.calls) == 1


async def test_rate_limiter_spaces_crypto_calls_on_virtual_time() -> None:
    http = Http()
    client, time = make(http, limits={"crypto": (5, 60.0), "default": (100, 1.0)})
    t0 = time.t
    for i in range(5):
        await client.get(f"/v2/aggs/ticker/X:C{i}USD/prev")
    assert time.t == t0 and time.sleeps == []
    await client.get("/v2/aggs/ticker/AAPL/prev")  # another bucket: not held up
    assert time.sleeps == []
    await client.get("/v2/aggs/ticker/X:C5USD/prev")  # the sixth waits for the window
    assert time.sleeps == [60.0] and time.t == t0 + 60 and len(http.calls) == 7


async def test_rate_limiter_gives_up_with_a_readable_error() -> None:
    time = Time()
    limiter = RateLimiter(1, 60.0, time.now, time.sleep)
    await limiter.acquire(10)
    with pytest.raises(MassiveError) as e:
        await limiter.acquire(10)
    assert e.value.kind == "rate_limited" and "1 such requests per 60 s" in str(e.value) and time.sleeps == []


async def test_retry_with_backoff_on_429_and_5xx() -> None:
    http = Http(Resp(429, {"error": "slow down"}), Resp(503, {}), Resp())
    client, time = make(http, limits={"default": (100, 1.0)}, backoff_s=(1.0, 2.0))
    assert (await client.get("/v2/aggs/ticker/AAPL/prev"))["status"] == "OK"
    assert len(http.calls) == 3
    assert time.sleeps[0] >= 1.0 and 2.0 in time.sleeps  # backoff, plus the limiter after the 429


async def test_retries_run_out() -> None:
    http = Http(Resp(500, {}), Resp(500, {}), Resp(500, {}))
    client, _ = make(http, backoff_s=(1.0, 2.0))
    with pytest.raises(MassiveError) as e:
        await client.get("/v2/aggs/ticker/AAPL/prev")
    assert e.value.kind == "unavailable" and len(http.calls) == 3


@pytest.mark.parametrize(
    "status, kind, needle",
    [(403, "not_entitled", "Not available on this data plan"), (401, "not_entitled", "data plan"), (404, "not_found", "unknown ticker"), (400, "bad_request", "rejected")],
)
async def test_client_errors_are_clear_and_not_retried(status: int, kind: str, needle: str) -> None:
    http = Http(Resp(status, {"message": f"bad thing apiKey={KEY} for you"}))
    client, _ = make(http)
    with pytest.raises(MassiveError) as e:
        await client.get("/v2/snapshot/x")
    assert e.value.kind == kind and needle in str(e.value) and len(http.calls) == 1
    assert KEY not in str(e.value)


async def test_errors_never_leak_the_key() -> None:
    boom = RuntimeError(f"GET https://api.massive.com/x?apiKey={KEY} failed, Authorization: Bearer {KEY}")
    http = Http(boom, boom, boom, boom)
    client, _ = make(http, backoff_s=(0.1,))
    with pytest.raises(MassiveError) as e:
        await client.get("/v2/aggs/ticker/AAPL/prev")
    assert KEY not in str(e.value) and "RuntimeError" in str(e.value)
    assert scrub(f"x apiKey={KEY}&y=1 Bearer {KEY} {KEY}", KEY).count("SECRET") == 0
    assert scrub("https://h/p?apikey=abc123&z=1", None) == "https://h/p?apikey=[redacted]&z=1"


async def test_no_key_is_a_clear_error_and_no_call() -> None:
    client = massive.client_for(SimpleNamespace(MASSIVE_API_KEY=None))
    with pytest.raises(MassiveError) as e:
        await client.get("/v2/aggs/ticker/AAPL/prev")
    assert e.value.kind == "no_key" and "No market-data key" in str(e.value)


async def test_probe_and_registry() -> None:
    assert (await massive.probe(SimpleNamespace(MASSIVE_API_KEY=None)))[0] == "none"
    a = massive.client_for(SimpleNamespace(MASSIVE_API_KEY="k1"))
    assert a is massive.client_for(SimpleNamespace(MASSIVE_API_KEY="k1"))  # one limiter and cache per key
    ok, _ = make(Http())
    assert (await massive.probe(None, ok))[0] == "massive"
    bad, _ = make(Http(Resp(401, {"message": f"bad key {KEY}"})))
    kind, detail = await massive.probe(None, bad)
    assert kind == "none" and KEY not in detail


async def test_oversized_and_non_json_responses() -> None:
    client, _ = make(Http(Resp(raw=b"x" * (massive.MAX_RESPONSE_BYTES + 1))))
    with pytest.raises(MassiveError, match="too large"):
        await client.get("/a")
    client, _ = make(Http(Resp(body=ValueError("no json"))))
    with pytest.raises(MassiveError, match="not JSON"):
        await client.get("/b")
