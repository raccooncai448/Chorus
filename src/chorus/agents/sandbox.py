"""Runs one agent-written tool in a throwaway child process (docs/notes/NOTES-massive.md).

The code is untrusted: a model wrote it. Each run gets

- a fresh interpreter (`python -I -S -B`), an empty environment (no API keys) and a fresh,
  empty working directory;
- on macOS, `sandbox-exec` with a deny-by-default profile: no network at all, no file writes,
  no file reads outside the Python installation, no exec of anything else. If sandbox-exec is
  missing or fails the startup self-test, the run falls back to the bare subprocess (mode
  'subprocess') and one warning is logged;
- CPU and (where the OS enforces it) address-space rlimits set by the child before the code
  runs, a memory poll from the parent on macOS, a wall-clock budget, and a kill when any is hit;
- restricted builtins and an allowlisted `__import__` in the namespace the code runs in.

The child has no network. `market(path, params)` inside it is an RPC over the stdin/stdout pipe:
the parent makes the real HTTP call through the gateway it was given (key, rate limiter, cache
and scrubbing all stay in the parent). Only asyncio subprocess APIs are used.
"""
from __future__ import annotations

import asyncio
import contextlib
import ctypes
import ctypes.util
import json
import logging
import os
import shutil
import signal
import sys
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from chorus.agents.massive import MassiveError, utc_today
from chorus.agents.toolbox import ALLOWED_IMPORTS

log = logging.getLogger("chorus.sandbox")

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
TIMEOUT_S = 3600.0  # wall clock spent in the child (time waiting on market() in the parent is not counted)
CPU_S = 3600
MEMORY_BYTES = 512 * 1024 * 1024
MAX_RESULT_CHARS = 20_000
MAX_LINE_BYTES = 256 * 1024  # one protocol line from the child; a longer one ends the run
MAX_OUTPUT_BYTES = 512 * 1024  # everything the child may write in one run
MAX_MARKET_CALLS = 12
MEMORY_POLL_S = 0.05

Gateway = Callable[[Any, Any], Awaitable[Any]]

SAFE_BUILTINS: tuple[str, ...] = (
    "abs", "all", "any", "bool", "bytes", "chr", "dict", "divmod", "enumerate", "filter", "float", "format",
    "frozenset", "hash", "int", "isinstance", "issubclass", "iter", "len", "list", "map", "max", "min", "next",
    "ord", "pow", "range", "repr", "reversed", "round", "set", "slice", "sorted", "str", "sum", "tuple", "zip",
    "True", "False", "None", "Exception", "ValueError", "KeyError", "IndexError", "TypeError", "ZeroDivisionError",
    "ArithmeticError", "LookupError", "RuntimeError", "StopIteration", "AssertionError", "OverflowError",
    "NotImplementedError",
)

# The child's whole program. It is passed with -c, so the child reads no file of ours.
CHILD = r'''
import sys, json
def _boot():
    import builtins, datetime, resource
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    job = json.loads(stdin.readline())
    def send(obj):
        stdout.write(json.dumps(obj, default=str).encode("utf-8") + b"\n")
        stdout.flush()
    def limit(name, value):
        try:
            res = getattr(resource, name)
            hard = resource.getrlimit(res)[1]
            v = value if hard == resource.RLIM_INFINITY else min(value, hard)
            resource.setrlimit(res, (v, v))
        except Exception:
            pass
    limit("RLIMIT_CPU", job["cpu_s"])
    limit("RLIMIT_AS", job["memory_bytes"])
    limit("RLIMIT_DATA", job["memory_bytes"])
    limit("RLIMIT_CORE", 0)
    limit("RLIMIT_FSIZE", 0)
    limit("RLIMIT_NPROC", 0)

    class ToolError(Exception):
        pass
    calls = [0]
    def market(path, params=None):
        calls[0] += 1
        if calls[0] > job["max_market_calls"]:
            raise ToolError("too many market() calls in one run (max %d)" % job["max_market_calls"])
        send({"op": "market", "path": path, "params": params})
        line = stdin.readline()
        if not line:
            raise SystemExit(3)
        reply = json.loads(line)
        if not reply.get("ok"):
            raise ToolError(reply.get("error") or "market() failed")
        return reply["data"]
    def today():
        return job["today"]
    def days_ago(n):
        return (datetime.date.fromisoformat(job["today"]) - datetime.timedelta(days=int(n))).isoformat()
    def ticker(symbol):
        s = str(symbol).strip().upper().lstrip("$")
        if ":" in s:
            return s
        for sep in ("-", "/"):
            if s.endswith(sep + "USD"):
                return "X:" + s[: -4] + "USD"
        return "X:" + s + "USD" if s in job["crypto"] else s
    allowed = set(job["imports"])
    def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level or name not in allowed:
            raise ImportError("import of %r is not allowed" % (name,))
        return builtins.__import__(name, globals, locals, fromlist, level)
    helpers = {"market": market, "today": today, "days_ago": days_ago, "ticker": ticker, "ToolError": ToolError}
    if job.get("unrestricted"):
        env = dict(helpers, __builtins__=builtins, __name__="tool")
    else:
        safe = {n: getattr(builtins, n) for n in job["builtins"]}
        safe["__import__"] = safe_import
        safe["print"] = lambda *a, **k: None
        env = dict(helpers, __builtins__=safe, __name__="tool")
    try:
        exec(compile(job["code"], "<tool>", "exec"), env)
        value = env["run"](job["args"])
        text = value if isinstance(value, str) else json.dumps(value, default=str, separators=(",", ":"))
        cap = job["max_result_chars"]
        if len(text) > cap:
            send({"op": "result", "text": text[:cap], "truncated": len(text)})
        else:
            send({"op": "result", "text": text})
    except SystemExit:
        raise
    except BaseException as e:
        where = ""
        tb = e.__traceback__
        while tb is not None:
            if tb.tb_frame.f_code.co_filename == "<tool>":
                where = tb.tb_lineno
            tb = tb.tb_next
        if isinstance(e, SyntaxError) and e.filename == "<tool>":
            where = e.lineno
        src = ""
        if where:
            lines = job["code"].splitlines()
            if 0 < where <= len(lines):
                src = lines[where - 1].strip()[:160]
        message = "%s: %s" % (type(e).__name__, str(e)[:600])
        if where:
            message += " (line %s: %s)" % (where, src)
        send({"op": "error", "message": message})
_boot()
'''

CRYPTO_SYMBOLS: tuple[str, ...] = (
    "BTC", "ETH", "SOL", "AVAX", "DOGE", "XRP", "ADA", "LTC", "BCH", "LINK", "DOT", "MATIC", "UNI", "ATOM",
    "XLM", "SHIB", "BNB", "TRX", "NEAR", "APT", "ARB", "OP", "SUI", "PEPE",
)


@dataclass
class RunResult:
    ok: bool
    text: str


def seatbelt_profile(executable: str, prefix: str) -> str:
    """Deny by default; allow only what the interpreter needs to start and import the stdlib."""
    q = json.dumps  # SBPL string literals are double-quoted with backslash escapes, as JSON's are
    return f"""(version 1)
(deny default)
(allow process-exec (literal {q(executable)}) (subpath {q(prefix)}))
(allow file-read* (subpath {q(prefix)}) (literal {q(executable)})
  (subpath "/usr/lib") (subpath "/System") (subpath "/private/var/db/dyld") (subpath "/Library/Apple")
  (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random") (literal "/"))
(allow file-read-metadata)
(allow file-write-data (literal "/dev/null"))
(allow sysctl-read)
(allow signal (target self))
"""


def _rss_reader() -> Callable[[int], int | None]:
    """Physical footprint of a pid in bytes via libproc (macOS). A no-op elsewhere: Linux
    enforces RLIMIT_AS in the child."""
    if sys.platform != "darwin":
        return lambda pid: None
    try:
        lib = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib", use_errno=True)
        fn = lib.proc_pid_rusage
        fn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        fn.restype = ctypes.c_int
    except (OSError, AttributeError):
        return lambda pid: None

    def read(pid: int) -> int | None:
        buf = (ctypes.c_uint64 * 64)()  # rusage_info_v2: a 16-byte uuid, then uint64 fields
        if fn(pid, 2, ctypes.byref(buf)) != 0:
            return None
        return int(buf[2 + 7])  # ri_phys_footprint

    return read


class Sandbox:
    def __init__(self, *, force_mode: str | None = None) -> None:
        self.mode: str | None = force_mode  # 'seatbelt' | 'subprocess'; None until the self-test ran
        self.executable = os.path.realpath(sys.executable)
        self.prefix = os.path.realpath(sys.base_prefix)
        self._rss = _rss_reader()

    def argv(self, mode: str) -> list[str]:
        python = [self.executable, "-I", "-S", "-B", "-c", CHILD]
        if mode == "seatbelt":
            return [SANDBOX_EXEC, "-p", seatbelt_profile(self.executable, self.prefix), *python]
        return python

    async def ensure_mode(self) -> str:
        """Pick the mode once: 'seatbelt' if sandbox-exec runs a trivial tool, else 'subprocess'."""
        if self.mode is not None:
            return self.mode
        mode = "subprocess"
        if sys.platform == "darwin" and os.access(SANDBOX_EXEC, os.X_OK):
            try:
                res = await self._run("seatbelt", "def run(args):\n    return args['x'] + 1\n", {"x": 41}, _no_gateway)
                if res.ok and res.text == "42":
                    mode = "seatbelt"
                else:
                    log.warning("sandbox-exec failed its self-test (%s)", res.text[:200])
            except Exception as e:  # noqa: BLE001 - any failure means: do not rely on it
                log.warning("sandbox-exec failed its self-test (%s)", type(e).__name__)
        if mode == "subprocess":
            log.warning(
                "OS sandbox unavailable: agent-written tools run in a plain subprocess "
                "(restricted code, empty environment, resource limits, but no kernel-level file or network denial)."
            )
        if self.mode is None:
            self.mode = mode
        return self.mode

    async def run(
        self,
        code: str,
        args: dict[str, Any],
        gateway: Gateway,
        *,
        timeout_s: float = TIMEOUT_S,
        cpu_s: int = CPU_S,
        memory_bytes: int = MEMORY_BYTES,
        unrestricted: bool = False,
        today: str | None = None,
    ) -> RunResult:
        """Run `run(args)` from `code`. Never raises for anything the code does. `unrestricted`
        (tests only) gives the code full builtins, to show that the OS sandbox alone holds."""
        mode = await self.ensure_mode()
        return await self._run(
            mode, code, args, gateway, timeout_s=timeout_s, cpu_s=cpu_s, memory_bytes=memory_bytes,
            unrestricted=unrestricted, today=today,
        )

    async def _run(
        self,
        mode: str,
        code: str,
        args: dict[str, Any],
        gateway: Gateway,
        *,
        timeout_s: float = TIMEOUT_S,
        cpu_s: int = CPU_S,
        memory_bytes: int = MEMORY_BYTES,
        unrestricted: bool = False,
        today: str | None = None,
    ) -> RunResult:
        job = {
            "code": code, "args": args, "cpu_s": cpu_s, "memory_bytes": memory_bytes,
            "max_result_chars": MAX_RESULT_CHARS, "max_market_calls": MAX_MARKET_CALLS,
            "imports": list(ALLOWED_IMPORTS), "builtins": list(SAFE_BUILTINS), "crypto": list(CRYPTO_SYMBOLS),
            "today": today or utc_today().isoformat(), "unrestricted": unrestricted,
        }
        loop = asyncio.get_running_loop()
        workdir = tempfile.mkdtemp(prefix="chorus-tool-")
        proc: asyncio.subprocess.Process | None = None
        watcher: asyncio.Task[None] | None = None
        over_memory = asyncio.Event()
        try:
            proc = await asyncio.create_subprocess_exec(
                *self.argv(mode),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                env={}, cwd=workdir, limit=MAX_LINE_BYTES, start_new_session=True,
            )
            assert proc.stdin is not None and proc.stdout is not None
            watcher = loop.create_task(self._watch_memory(proc, memory_bytes, over_memory))
            await _send(proc, job)
            budget = timeout_s
            written = 0
            while True:
                if budget <= 0:
                    return RunResult(False, f"Timed out: the tool ran for more than {timeout_s:g} s and was stopped.")
                t0 = loop.time()
                try:
                    line = await asyncio.wait_for(proc.stdout.readline(), budget)
                except TimeoutError:
                    return RunResult(False, f"Timed out: the tool ran for more than {timeout_s:g} s and was stopped.")
                except (ValueError, asyncio.LimitOverrunError):
                    return RunResult(False, "The tool wrote too much output and was stopped.")
                budget -= loop.time() - t0
                written += len(line)
                if written > MAX_OUTPUT_BYTES:
                    return RunResult(False, "The tool wrote too much output and was stopped.")
                if not line:
                    code_ = await proc.wait()
                    if over_memory.is_set():
                        return RunResult(False, f"The tool used more than {memory_bytes // 2**20} MB of memory and was stopped.")
                    if code_ == -signal.SIGXCPU:
                        return RunResult(False, f"The tool used more than {cpu_s} s of CPU and was stopped.")
                    return RunResult(False, f"The tool process ended without a result (exit {code_}).")
                try:
                    msg = json.loads(line)
                    op = msg.get("op")
                except (ValueError, AttributeError):
                    return RunResult(False, "The tool wrote invalid output and was stopped.")
                if op == "market":
                    await _send(proc, await _serve(gateway, msg.get("path"), msg.get("params")))
                elif op == "result":
                    text = str(msg.get("text", ""))
                    if msg.get("truncated"):
                        text += (
                            f"\n[truncated: the result was {msg['truncated']} characters, over the "
                            f"{MAX_RESULT_CHARS} limit. Return less: aggregate, or cap the rows.]"
                        )
                    return RunResult(True, text)
                elif op == "error":
                    return RunResult(False, str(msg.get("message", "the tool failed"))[:2000])
                else:
                    return RunResult(False, "The tool wrote invalid output and was stopped.")
        except (BrokenPipeError, ConnectionResetError):
            if over_memory.is_set():
                return RunResult(False, f"The tool used more than {memory_bytes // 2**20} MB of memory and was stopped.")
            return RunResult(False, "The tool process ended unexpectedly.")
        except OSError as e:
            return RunResult(False, f"The tool could not be started ({type(e).__name__}).")
        finally:
            if watcher is not None:
                watcher.cancel()
            if proc is not None:
                _kill(proc)
                with contextlib.suppress(Exception):
                    await asyncio.shield(proc.wait())
                transport = getattr(proc, "_transport", None)
                if transport is not None:
                    transport.close()
            shutil.rmtree(workdir, ignore_errors=True)

    async def _watch_memory(self, proc: asyncio.subprocess.Process, cap: int, flag: asyncio.Event) -> None:
        while proc.returncode is None:
            used = self._rss(proc.pid)
            if used is not None and used > cap:
                flag.set()
                _kill(proc)
                return
            await asyncio.sleep(MEMORY_POLL_S)


async def _send(proc: asyncio.subprocess.Process, obj: Any) -> None:
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(obj, default=str).encode("utf-8") + b"\n")
    await proc.stdin.drain()


async def _serve(gateway: Gateway, path: Any, params: Any) -> dict[str, Any]:
    try:
        return {"ok": True, "data": await gateway(path, params)}
    except asyncio.CancelledError:
        raise
    except MassiveError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 - the text of an unknown error could carry a URL; give the class only
        return {"ok": False, "error": f"market() failed: {type(e).__name__}"}


async def _no_gateway(path: Any, params: Any) -> Any:
    raise MassiveError("market() is not available here.")


def _kill(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError, OSError):
        proc.kill()


SANDBOX = Sandbox()
