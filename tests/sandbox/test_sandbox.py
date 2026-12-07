"""The real sandbox: every test starts child processes, so this directory is not part of
`make quick`. The OS-level checks run code with `unrestricted=True` (full builtins), to show
that the kernel sandbox holds even if the AST and builtins layers were bypassed; they are
skipped where only the subprocess fallback is available."""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import pytest

from chorus.agents import sandbox as sb
from chorus.agents.massive import MassiveError
from chorus.agents.prompts import TOOLBOX_GUIDE
from chorus.agents.sandbox import MAX_MARKET_CALLS, MAX_RESULT_CHARS, Sandbox

BOX = Sandbox()
PROJECT_ENV = Path(__file__).resolve().parents[2] / ".env"


async def no_market(path: Any, params: Any) -> Any:
    raise MassiveError("No market-data key is configured (MASSIVE_API_KEY), so market() is unavailable.", "no_key")


async def run(code: str, args: dict[str, Any] | None = None, gateway: Any = no_market, **kw: Any):
    return await BOX.run(code, args or {}, gateway, **kw)


async def seatbelt() -> None:
    if await BOX.ensure_mode() != "seatbelt":
        pytest.skip("no OS sandbox on this machine: running in the subprocess fallback")


async def test_runs_a_tool_and_returns_json() -> None:
    res = await run("import statistics\ndef run(args):\n    return {'mean': statistics.mean(args['xs']), 'n': len(args['xs'])}", {"xs": [1, 2, 6]})
    assert (res.ok, res.text) == (True, '{"mean":3,"n":3}')
    assert (await run("def run(args):\n    return 'plain text'")).text == "plain text"
    assert await BOX.ensure_mode() in ("seatbelt", "subprocess")


async def test_helpers_and_market_rpc_with_a_fake_gateway() -> None:
    seen: list[tuple[Any, Any]] = []

    async def gateway(path: Any, params: Any) -> Any:
        seen.append((path, params))
        if "ZZZ" in path:
            raise MassiveError("Not found (HTTP 404) for /x: unknown ticker or endpoint.", "not_found")
        return {"results": [{"c": 10.0, "t": 1}, {"c": 12.0, "t": 2}]}

    code = (
        "def run(args):\n"
        "    data = market('/v2/aggs/ticker/' + ticker(args['symbol']) + '/range/1/day/' + days_ago(7) + '/' + today(), {'limit': 5})\n"
        "    closes = [b['c'] for b in data.get('results') or []]\n"
        "    return {'last': closes[-1], 'tickers': [ticker('btc'), ticker('sol-usd'), ticker('$nvda'), ticker('X:ETHUSD')]}\n"
    )
    res = await run(code, {"symbol": "BTC"}, gateway, today="2026-12-07")
    assert res.ok and res.text == '{"last":12.0,"tickers":["X:BTCUSD","X:SOLUSD","NVDA","X:ETHUSD"]}'
    assert seen == [("/v2/aggs/ticker/X:BTCUSD/range/1/day/2026-11-30/2026-12-07", {"limit": 5})]

    res = await run("def run(args):\n    return market('/v2/aggs/ticker/ZZZ/prev')", {}, gateway)
    assert not res.ok and res.text.startswith("ToolError: Not found (HTTP 404)") and "line 2" in res.text

    caught = "def run(args):\n    try:\n        market('/ZZZ')\n    except ToolError as e:\n        return 'handled: ' + str(e)[:9]"
    assert (await run(caught, {}, gateway)).text == "handled: Not found"


async def test_without_a_key_market_raises_a_clear_error() -> None:
    res = await run("def run(args):\n    return market('/v2/aggs/ticker/AAPL/prev')")
    assert not res.ok and "No market-data key is configured" in res.text


async def test_gateway_failures_never_carry_raw_exception_text() -> None:
    async def gateway(path: Any, params: Any) -> Any:
        raise RuntimeError("https://api.massive.com/x?apiKey=SECRET")

    res = await run("def run(args):\n    return market('/x')", {}, gateway)
    assert not res.ok and "SECRET" not in res.text and "RuntimeError" in res.text


async def test_market_calls_per_run_are_capped() -> None:
    calls = 0

    async def gateway(path: Any, params: Any) -> Any:
        nonlocal calls
        calls += 1
        return {}

    res = await run("def run(args):\n    for i in range(100):\n        market('/x')\n    return 1", {}, gateway)
    assert not res.ok and "too many market() calls" in res.text and calls == MAX_MARKET_CALLS


async def test_the_prompt_example_runs() -> None:
    day = 86_400_000
    bars = [{"t": 1_796_000_000_000 + i * day, "o": 100 + i, "h": 102 + i, "l": 99 + i, "c": 101 + i, "v": 5} for i in range(10)]

    async def gateway(path: Any, params: Any) -> Any:
        return {"results": bars}

    code = TOOLBOX_GUIDE.split("and code:\n\n", 1)[1]
    res = await run(code, {"symbol": "btc", "days": 30}, gateway, today="2026-12-07")
    assert res.ok, res.text
    assert '"symbol":"X:BTCUSD"' in res.text and '"return_pct":8.91' in res.text and '"max_drawdown_pct":0.0' in res.text


async def test_errors_name_the_exception_and_the_line() -> None:
    res = await run("def run(args):\n    x = {}\n    return x['nope']")
    assert (res.ok, res.text) == (False, "KeyError: 'nope' (line 3: return x['nope'])")
    assert "ZeroDivisionError" in (await run("def run(args):\n    return 1 / 0")).text
    assert "SyntaxError" in (await run("def run(args):\n    return (")).text


async def test_restricted_namespace_inside_the_child() -> None:
    """The second layer, exercised directly: this code never went through the validator."""
    for code, needle in [
        ("def run(args):\n    import os\n    return 1", "import of 'os' is not allowed"),
        ("import socket\ndef run(args):\n    return 1", "import of 'socket' is not allowed"),
        ("def run(args):\n    return open('/etc/hosts').read()", "name 'open' is not defined"),
        ("def run(args):\n    return eval('1+1')", "name 'eval' is not defined"),
        ("def run(args):\n    return __import__('os').getcwd()", "not allowed"),
        ("def run(args):\n    return getattr(args, 'x')", "name 'getattr' is not defined"),
    ]:
        res = await run(code)
        assert not res.ok and needle in res.text, (code, res.text)


async def test_wall_clock_timeout_kills_the_child() -> None:
    t0 = time.monotonic()
    res = await run("def run(args):\n    while True:\n        pass", timeout_s=0.5)
    assert not res.ok and "Timed out" in res.text and time.monotonic() - t0 < 3.0


async def test_cpu_limit() -> None:
    t0 = time.monotonic()
    res = await run("def run(args):\n    while True:\n        pass", timeout_s=8.0, cpu_s=1)
    assert not res.ok and ("CPU" in res.text or "Timed out" in res.text) and time.monotonic() - t0 < 6.0


async def test_memory_limit() -> None:
    cap = 150 * 1024 * 1024
    grow = "def run(args):\n    x = []\n    while True:\n        x.append('a' * 1000000)"
    res = await run(grow, memory_bytes=cap, timeout_s=10.0)
    assert not res.ok and ("memory" in res.text or "MemoryError" in res.text), res.text
    res = await run("def run(args):\n    return len([0] * (60 * 1024 * 1024))", memory_bytes=cap, timeout_s=10.0)
    assert not res.ok and ("memory" in res.text or "MemoryError" in res.text), res.text


async def test_result_and_output_caps() -> None:
    res = await run("def run(args):\n    return 'x' * 100000")
    assert res.ok and res.text.startswith("x" * MAX_RESULT_CHARS + "\n[truncated: the result was 100000 characters")
    res = await run("import sys\ndef run(args):\n    sys.stdout.write('y' * 3000000)\n    sys.stdout.flush()\n    return 1", unrestricted=True)
    assert not res.ok and "too much output" in res.text
    res = await run("import sys\ndef run(args):\n    sys.stdout.write('not json\\n')\n    sys.stdout.flush()\n    return 1", unrestricted=True)
    assert not res.ok and "invalid output" in res.text
    res = await run("import os\ndef run(args):\n    os._exit(7)", unrestricted=True)
    assert not res.ok and "exit 7" in res.text


async def test_the_environment_is_empty_and_the_cwd_is_fresh() -> None:
    os.environ["CHORUS_TEST_SECRET"] = "leak-me"
    try:
        res = await run("import os\ndef run(args):\n    return sorted(os.environ)", unrestricted=True)
        assert res.ok and set(json.loads(res.text)) <= {"__CF_USER_TEXT_ENCODING", "LC_CTYPE"}
        res = await run("import os\ndef run(args):\n    return os.getcwd()", unrestricted=True)
    finally:
        del os.environ["CHORUS_TEST_SECRET"]
    if res.ok:  # the fallback can read its cwd; the OS sandbox denies even that
        assert "chorus-tool-" in res.text and not os.path.exists(res.text.strip('"'))  # removed after the run


async def test_no_network_from_the_child() -> None:
    await seatbelt()
    code = "import socket\ndef run(args):\n    socket.create_connection(('1.1.1.1', 443), timeout=3)\n    return 'connected'"
    res = await run(code, unrestricted=True)
    assert not res.ok and "PermissionError" in res.text
    dns = "import socket\ndef run(args):\n    return socket.gethostbyname('api.massive.com')"
    assert not (await run(dns, unrestricted=True)).ok
    listen = "import socket\ndef run(args):\n    s = socket.socket()\n    s.bind(('127.0.0.1', 0))\n    s.listen(1)\n    return 'listening'"
    assert not (await run(listen, unrestricted=True)).ok


async def test_no_file_reads_outside_python_and_no_writes() -> None:
    await seatbelt()
    home_file = Path.home() / ".zshrc"
    targets = [str(PROJECT_ENV), str(home_file), str(Path.home()), "/etc/passwd"]
    for target in targets:
        code = f"import os\ndef run(args):\n    p = {target!r}\n    return os.listdir(p) if os.path.isdir(p) else open(p).read()[:10]"
        res = await run(code, unrestricted=True)
        assert not res.ok and ("PermissionError" in res.text or "FileNotFoundError" in res.text), (target, res.text)
        if os.path.exists(target):
            assert "PermissionError" in res.text, (target, res.text)
    for target in ["x.txt", "/tmp/chorus-sandbox-test.txt", str(Path.home() / "chorus-sandbox-test.txt")]:
        res = await run(f"def run(args):\n    open({target!r}, 'w').write('hi')\n    return 'wrote'", unrestricted=True)
        assert not res.ok and "PermissionError" in res.text, (target, res.text)
        assert not os.path.exists(target)


async def test_no_other_programs() -> None:
    await seatbelt()
    code = "import subprocess\ndef run(args):\n    return subprocess.run(['/bin/ls', '/'], capture_output=True).returncode"
    res = await run(code, unrestricted=True)
    assert not res.ok


async def test_parallel_runs_are_independent() -> None:
    results = await asyncio.gather(*(run("def run(args):\n    return args['i'] * 2", {"i": i}) for i in range(8)))
    assert [r.text for r in results] == [str(i * 2) for i in range(8)]


async def test_fallback_mode_still_runs_restricted() -> None:
    plain = Sandbox(force_mode="subprocess")
    res = await plain.run("def run(args):\n    return args['x'] + 1", {"x": 1}, no_market)
    assert (res.ok, res.text) == (True, "2")
    assert not (await plain.run("def run(args):\n    import os\n    return 1", {}, no_market)).ok
    res = await plain.run("import os, json\ndef run(args):\n    return sorted(os.environ)", {}, no_market, unrestricted=True)
    # no API keys reach the child even without the OS sandbox: only what the OS itself sets
    assert res.ok and set(json.loads(res.text)) <= {"__CF_USER_TEXT_ENCODING", "LC_CTYPE"}


async def test_self_test_failure_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sb, "SANDBOX_EXEC", "/nonexistent/sandbox-exec")
    fresh = Sandbox()
    assert await fresh.ensure_mode() == "subprocess"
    assert (await fresh.run("def run(args):\n    return 1", {}, no_market)).ok
