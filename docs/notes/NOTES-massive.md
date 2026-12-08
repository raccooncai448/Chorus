# Market data (Massive) and the agent-written toolbox

Probed on 2026-12-07 with the key in `.env` (`MASSIVE_API_KEY`). Massive is the market-data API
formerly called Polygon.io; `https://api.massive.com` and the legacy `https://api.polygon.io` serve
the same REST API. Auth is `Authorization: Bearer <key>` (an `apiKey` query parameter also works;
Chorus only ever uses the header, so the key is never part of a URL).

## What this key's plan allows (observed, not from the docs)

| Endpoint | Stocks (AAPL, NVDA, SPY) | Crypto (X:BTCUSD, ...) |
|---|---|---|
| `/v2/aggs/ticker/{t}/range/1/day/{from}/{to}` | 200, includes today's partial bar | 200, status `DELAYED`, only up to the last complete UTC day |
| `.../range/1/hour/...` | 200, up to the current hour | 200, up to 23:00 UTC yesterday; about 833 bars per page (`next_url` beyond that), so ask for at most 30 days |
| `.../range/1/minute/...` | 200 | 403 "plan doesn't include this data timeframe" |
| `/v2/aggs/ticker/{t}/prev` | 200 | 200 |
| `/v2/snapshot/locale/us/markets/stocks/tickers/{t}` | 200, real time (last trade within a second) | n/a |
| `/v2/snapshot/locale/global/markets/crypto/tickers/{t}`, `/v1/last/crypto/BTC/USD` | n/a | 403 NOT_AUTHORIZED |
| `/v3/snapshot?ticker.any_of=` | 200 | per-ticker `NOT_ENTITLED` |
| `/v2/last/trade/{t}` | 200 | n/a |
| `/v2/snapshot/locale/us/markets/stocks/gainers` | 200 | n/a |
| `/v3/reference/tickers?search=&market=`, `/v3/reference/tickers/{t}` | 200 | 200 (search needs `market=`; without it the results are alphabetical noise) |
| `/v2/reference/news?ticker=` | 200, minutes old | `X:BTCUSD` returns nothing; `BTC`, `ETH`, `SOL` return years-old or unrelated stock articles: treated as unavailable |
| `/v1/indicators/{sma,ema,rsi}/{t}` | 200 | 200 (but each call costs crypto quota; computing from bars is cheaper) |
| `/v1/marketstatus/now` | 200 | |
| `/v1/open-close/{t}/{date}` | 200 | |
| Indices `I:SPX`, forex `C:EURUSD`, options `O:...` day bars | 200 (indices `DELAYED`) | |

Rate limits: crypto calls are on a 5 requests/minute tier (the sixth within a minute is a 429
"exceeded the maximum requests per minute"); 403 answers appear to count. Stocks and reference
calls are not limited in practice (a burst of 25 parallel calls all returned 200; `/v2/last/trade`
advertises `x-ratelimit-limit: 50000`). The two tiers are independent: stock calls kept working
while crypto was returning 429.

Other observations: an unknown ticker on the aggregates endpoint is a 200 with no `results` key;
on the stock snapshot it is a 404. Stock day-bar timestamps are midnight US Eastern (05:00 UTC),
except that today's partial bar was stamped 02:00 UTC, so the date of a stock day bar is taken as
the UTC date of `t + 12 h`. Funding rates and open interest do not exist at this provider.

## Design: no preset market-data tools

There are no built-in market-data tools and no simulated fallback. A chat starts with an empty
shared toolbox; the agents write the tools they need (`create_tool`) and every agent and sub-agent
of that chat can then call them. The system prompt carries the table above in compact form, plus
one example tool as text. Built-in tools are exactly: `submit_answer`, `board_search`, `board_get`,
`delegate`, `create_tool`, `list_tools`. Any other tool name in an event is a toolbox tool.

- `agents/toolbox.py`: the validator and the per-chat registry (`ChatRuntime.toolbox`). Re-creating
  a name replaces the tool and bumps its version. Deleting the chat drops the runtime and with it
  the toolbox. `Toolbox.rebuild(events, labels)` reconstructs it from the log: fold `tool_started`
  events with `tool == "create_tool"` whose matching `tool_finished` has `ok == true` (matched per
  `(agent_id, request_id)` in order; `create_tool` is synchronous, so in practice the two events are
  adjacent); `times_used` is the count of `tool_finished` events for that tool name.
  `Engine.recover_chats` does this for `--recover`.
- `agents/sandbox.py`: runs one tool call. Fresh `python -I -S -B -c <bootstrap>` child per call,
  empty environment, fresh empty cwd, `sandbox-exec` with a deny-default profile on macOS (no
  network, no writes, reads only inside the Python installation and system libraries, exec only of
  that interpreter), rlimits set by the child (CPU; address space where the OS honours it), a parent
  memory poll through libproc on macOS (macOS does not enforce `RLIMIT_AS`), a one-hour wall-clock
  budget for the child (time spent waiting for `market()` in the parent is not counted), stdout
  caps, and restricted builtins plus an allowlisted `__import__` in the exec namespace. If
  `sandbox-exec` is missing or fails the self-test the mode is `subprocess` and one warning is
  logged. The mode is in `GET /api/config` as `sandbox`.
- `market(path, params)` inside tool code is an RPC over the child's stdin/stdout to the parent,
  which calls `MassiveClient.get` (`agents/massive.py`): path must start with `/`, host is fixed,
  credentials supplied by a tool are dropped, the key is added in the parent only. At most 12
  `market()` calls per run.
- `agents/massive.py`: one client per key per process. Sliding-window rate limiter per tier (crypto
  5 per 61 s, waits up to 65 s for a slot and then fails with a readable message; default 40/s),
  retry with backoff on 429/5xx/connection errors (1.5 s, 4 s, 10 s, or `Retry-After`), TTL cache
  keyed by path and params (crypto 15 min since it is end-of-day, stock bars 60 s, snapshots 20 s,
  news 5 min, ticker reference 1 h), and identical concurrent calls share one request. Error texts
  are built from the status code and the provider's message with the key scrubbed; unknown
  exceptions are reported by class name only.

Three layers stand between model-written code and the machine: the AST validator at creation
(imports allowlist, no underscore or interpreter attributes, no eval/exec/open/getattr and so on,
8 KB), the restricted namespace in the child, and the OS sandbox. Only the third is a security
boundary; the first two mostly give the model early, precise errors. In `subprocess` mode the
third is missing: code that defeated the first two could read files the server's user can read
and open sockets, though it would still have an empty environment.

## Without a key

`market()` raises "No market-data key is configured (MASSIVE_API_KEY)". `GET /api/config` reports
`market_data: "none"` (also when the startup probe call fails; `market_data_detail` says why).
