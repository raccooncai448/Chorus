"""Massive (massive.com, formerly Polygon.io) REST gateway: the only door from agent-written
tools to the outside world (docs/notes/NOTES-massive.md).

    client = MassiveClient(api_key)
    data = await client.get("/v2/aggs/ticker/AAPL/prev")        # dict, or raises MassiveError

One client per key per process (`client_for`), so every chat shares one rate limiter and one
TTL cache. The key travels in the Authorization header only: it is never part of a URL, and
every error text is scrubbed before it leaves this module. Waiting uses asyncio.sleep only.
"""
from __future__ import annotations

import asyncio
import datetime
import logging
import re
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

log = logging.getLogger("chorus.massive")

BASE_URL = "https://api.massive.com"
TIMEOUT_S = 15.0
MAX_RESPONSE_BYTES = 4_000_000
BACKOFF_S: tuple[float, ...] = (1.5, 4.0, 10.0)
MAX_RETRY_AFTER_S = 20.0
MAX_CACHE_ENTRIES = 512

# Observed for this key (NOTES-massive.md): crypto is on a 5 requests/minute tier, stocks and
# reference data are effectively unlimited (a burst of 25 passed). The limits are (calls, seconds).
LIMITS: dict[str, tuple[int, float]] = {"crypto": (5, 61.0), "default": (40, 1.0)}
MAX_LIMITER_WAIT_S = 65.0  # one full crypto window: a sixth call in a burst waits instead of failing

NO_KEY = "No market-data key is configured (MASSIVE_API_KEY), so market() is unavailable."
_PATH_RE = re.compile(r"^/[A-Za-z0-9_\-./:%]*$")
_SECRET_PARAMS = {"apikey", "api_key", "key", "token", "authorization"}


class MassiveError(Exception):
    """A failure the model can read and relay. `kind`: bad_request | not_entitled | not_found |
    rate_limited | unavailable | no_key."""

    def __init__(self, message: str, kind: str = "unavailable", status: int | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status


def scrub(text: str, key: str | None) -> str:
    """Remove the key, and any key-like query parameter, from text bound for a log or a model."""
    out = str(text)
    if key:
        out = out.replace(key, "[redacted]")
    out = re.sub(r"(?i)\b(apikey|api_key|token)=[^&\s\"']+", r"\1=[redacted]", out)
    return re.sub(r"(?i)bearer\s+[A-Za-z0-9._\-]+", "Bearer [redacted]", out)


def utc_today() -> datetime.date:
    return datetime.datetime.now(datetime.UTC).date()


def bucket_of(path: str, params: dict[str, Any]) -> str:
    """Which rate limit a call counts against."""
    hay = path + " " + " ".join(str(v) for v in params.values())
    if "X:" in hay.upper() or "/crypto" in path.lower():
        return "crypto"
    return "default"


def ttl_of(path: str, bucket: str) -> float:
    """Seconds a response may be reused. Crypto on this plan is end-of-day, so it keeps longest."""
    p = path.lower()
    if "/reference/tickers" in p:
        return 3600.0
    if "/reference/news" in p:
        return 300.0
    if "/marketstatus" in p:
        return 60.0
    if bucket == "crypto":
        return 900.0
    if "/snapshot" in p or "/last/" in p:
        return 20.0
    return 60.0


def clean_request(path: object, params: object) -> tuple[str, dict[str, str]]:
    """Validate what a tool asked for. The host is fixed and the key is ours to add."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise MassiveError("market(path, params): path must be a string starting with '/'.", "bad_request")
    if "?" in path:
        raise MassiveError("market(path, params): put query parameters in params, not in the path.", "bad_request")
    if len(path) > 300 or ".." in path or "//" in path or not _PATH_RE.match(path):
        raise MassiveError(f"market(): invalid path {path[:80]!r}.", "bad_request")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise MassiveError("market(path, params): params must be a dict or None.", "bad_request")
    out: dict[str, str] = {}
    for k, v in params.items():
        name = str(k)
        if name.lower() in _SECRET_PARAMS:
            continue  # the parent adds the credentials; a tool never supplies its own
        if isinstance(v, bool):
            out[name] = "true" if v else "false"
        elif isinstance(v, (str, int, float)):
            out[name] = str(v)
        elif v is not None:
            raise MassiveError(f"market(): parameter {name!r} must be a string, number or boolean.", "bad_request")
    if len(out) > 24 or any(len(v) > 300 for v in out.values()):
        raise MassiveError("market(): too many or too long parameters.", "bad_request")
    return path, out


class RateLimiter:
    """Sliding window: at most `limit` acquisitions in any `per_s` seconds."""

    def __init__(
        self, limit: int, per_s: float, clock: Callable[[], float], sleep: Callable[[float], Awaitable[Any]]
    ) -> None:
        self.limit = limit
        self.per_s = per_s
        self._clock = clock
        self._sleep = sleep
        self._stamps: deque[float] = deque()

    def wait_needed(self) -> float:
        now = self._clock()
        while self._stamps and now - self._stamps[0] >= self.per_s:
            self._stamps.popleft()
        if len(self._stamps) < self.limit:
            return 0.0
        return self._stamps[0] + self.per_s - now

    async def acquire(self, max_wait_s: float) -> None:
        waited = 0.0
        while True:
            wait = self.wait_needed()  # check and take are one synchronous block
            if wait <= 0:
                self._stamps.append(self._clock())
                return
            if waited + wait > max_wait_s:
                raise MassiveError(
                    f"Rate limit: this data plan allows {self.limit} such requests per {round(self.per_s)} s "
                    f"and they are used up; a slot frees in about {int(wait) + 1} s. Ask for less, or try again.",
                    "rate_limited",
                )
            await self._sleep(wait)
            waited += wait

    def penalise(self) -> None:
        """The server said 429: treat the window as full from now."""
        now = self._clock()
        self._stamps.clear()
        self._stamps.extend([now] * self.limit)


class MassiveClient:
    def __init__(
        self,
        api_key: str | None,
        *,
        base_url: str = BASE_URL,
        http: Any | None = None,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        limits: dict[str, tuple[int, float]] | None = None,
        backoff_s: tuple[float, ...] = BACKOFF_S,
        max_wait_s: float = MAX_LIMITER_WAIT_S,
    ) -> None:
        self._key = api_key or None
        self.base_url = base_url.rstrip("/")
        self._http = http
        self._http_loop: Any = None
        self._clock = clock or (lambda: asyncio.get_running_loop().time())
        self._sleep = sleep
        self.backoff_s = backoff_s
        self.max_wait_s = max_wait_s
        self.limiters = {
            name: RateLimiter(n, per, self._clock, sleep) for name, (n, per) in (limits or LIMITS).items()
        }
        self._cache: dict[str, tuple[float, Any]] = {}
        self._inflight: dict[str, asyncio.Future[Any]] = {}
        self.http_calls = 0  # real requests sent, for tests and notes

    @property
    def has_key(self) -> bool:
        return self._key is not None

    def scrub(self, text: str) -> str:
        return scrub(text, self._key)

    def url(self, path: str) -> str:
        return self.base_url + path

    @staticmethod
    def cache_key(path: str, params: dict[str, str]) -> str:
        return path + "?" + "&".join(f"{k}={params[k]}" for k in sorted(params))

    def _client(self) -> Any:
        if self._http is not None and self._http_loop is None:
            return self._http  # injected
        loop = asyncio.get_running_loop()
        if self._http is None or self._http_loop is not loop:
            self._http = httpx.AsyncClient(timeout=TIMEOUT_S, follow_redirects=False)
            self._http_loop = loop
        return self._http

    async def close(self) -> None:
        if self._http is not None and self._http_loop is not None:
            await self._http.aclose()
            self._http = None

    # ---- the one entry point ----

    async def get(self, path: object, params: object = None, *, ttl_s: float | None = None) -> Any:
        """GET `path` and return the decoded JSON. Identical concurrent calls share one request,
        and a fresh enough earlier answer is reused, so agents asking for the same thing cost
        the quota once. Raises MassiveError with a message that is safe to show."""
        clean_path, clean_params = clean_request(path, params)
        if self._key is None:
            raise MassiveError(NO_KEY, "no_key")
        key = self.cache_key(clean_path, clean_params)
        hit = self._cache.get(key)
        if hit is not None and hit[0] > self._clock():
            return hit[1]
        pending = self._inflight.get(key)
        if pending is not None:
            return await asyncio.shield(pending)
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._inflight[key] = future
        try:
            bucket = bucket_of(clean_path, clean_params)
            data = await self._fetch(clean_path, clean_params, bucket)
            ttl = ttl_of(clean_path, bucket) if ttl_s is None else ttl_s
            if len(self._cache) >= MAX_CACHE_ENTRIES:
                now = self._clock()
                self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
                if len(self._cache) >= MAX_CACHE_ENTRIES:
                    self._cache.clear()
            self._cache[key] = (self._clock() + ttl, data)
            future.set_result(data)
            return data
        except BaseException as e:
            shared = e if isinstance(e, MassiveError) else MassiveError("The market data request was interrupted.")
            future.set_exception(shared)
            future.exception()  # mark retrieved: nobody else may be waiting
            raise
        finally:
            self._inflight.pop(key, None)

    async def _fetch(self, path: str, params: dict[str, str], bucket: str) -> Any:
        limiter = self.limiters.get(bucket) or self.limiters["default"]
        attempt = 0
        while True:
            await limiter.acquire(self.max_wait_s)
            retry_after: float | None = None
            try:
                self.http_calls += 1
                resp = await self._client().get(
                    self.url(path), params=params, headers={"Authorization": f"Bearer {self._key}"}
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001 - timeouts and connection errors are retried, then reported
                failure = MassiveError(f"Market data request failed: {type(e).__name__}.", "unavailable")
            else:
                status = int(resp.status_code)
                if status == 200:
                    return self._decode(resp)
                failure = self._error(status, resp, path)
                if status == 429:
                    limiter.penalise()
                elif status < 500:
                    raise failure
                retry_after = _retry_after(resp)
            if attempt >= len(self.backoff_s):
                raise failure
            delay = self.backoff_s[attempt] if retry_after is None else min(retry_after, MAX_RETRY_AFTER_S)
            attempt += 1
            await self._sleep(delay)

    def _decode(self, resp: Any) -> Any:
        body = resp.content
        if len(body) > MAX_RESPONSE_BYTES:
            raise MassiveError(
                "The response was too large; ask for a shorter date range or a smaller limit.", "bad_request"
            )
        try:
            return resp.json()
        except ValueError:
            raise MassiveError("Market data returned a response that is not JSON.", "unavailable") from None

    def _error(self, status: int, resp: Any, path: str) -> MassiveError:
        detail = ""
        try:
            body = resp.json()
            if isinstance(body, dict):
                detail = str(body.get("message") or body.get("error") or "")
        except ValueError:
            detail = ""
        detail = " ".join(self.scrub(detail).split())[:200]
        if status in (401, 403):
            kind = "not_entitled"
            text = f"Not available on this data plan (HTTP {status}) for {path}."
        elif status == 404:
            kind, text = "not_found", f"Not found (HTTP 404) for {path}: unknown ticker or endpoint."
        elif status == 429:
            kind, text = "rate_limited", "Rate limited by the data provider (HTTP 429); try again in a minute."
        elif status >= 500:
            kind, text = "unavailable", f"The data provider had an error (HTTP {status})."
        else:
            kind, text = "bad_request", f"The data provider rejected the request (HTTP {status}) for {path}."
        if detail and status not in (401, 403, 429):
            text += f" It said: {detail}"
        return MassiveError(text, kind, status)


def _retry_after(resp: Any) -> float | None:
    try:
        raw = resp.headers.get("retry-after")
        return max(0.0, float(raw)) if raw is not None else None
    except (AttributeError, TypeError, ValueError):
        return None


# ---- process-wide registry ----

_CLIENTS: dict[str, MassiveClient] = {}
_NO_KEY_CLIENT = MassiveClient(None)


def client_for(settings: Any) -> MassiveClient:
    """The shared client for the key in `settings` (one limiter and cache per process)."""
    key = getattr(settings, "MASSIVE_API_KEY", None)
    if not key:
        return _NO_KEY_CLIENT
    client = _CLIENTS.get(key)
    if client is None:
        client = _CLIENTS[key] = MassiveClient(key)
    return client


async def probe(settings: Any, client: MassiveClient | None = None) -> tuple[str, str]:
    """One cheap call. ('massive' | 'none', detail). Never raises, never includes the key."""
    c = client or client_for(settings)
    if not c.has_key:
        return "none", "MASSIVE_API_KEY is not set: agent-written tools cannot fetch market data."
    try:
        await c.get("/v1/marketstatus/now")
    except asyncio.CancelledError:
        raise
    except MassiveError as e:
        return "none", c.scrub(f"Massive is unavailable: {e}")
    except Exception as e:  # noqa: BLE001 - the probe must never take the server down
        return "none", f"Massive is unavailable: {type(e).__name__}."
    return "massive", "Massive market data responded (stocks real-time; crypto end-of-day, 5 requests/min)."
