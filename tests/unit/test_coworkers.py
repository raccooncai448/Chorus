"""Simulated co-workers: trigger logic, the serial loop and its guards, and the API around them.
The model client is a stub; the loop tests run on the virtual-time loop."""
from __future__ import annotations

import asyncio
import random
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from chorus import coworkers as cw
from chorus import live as live_mod
from chorus.api.app import create_app
from chorus.config import sim_settings
from chorus.coworkers import CoworkerSim, addressed_names, leading_name, mentioned_names, plans_for
from chorus.player import LiveKit
from tests.helpers import Trace, with_engine


def speak(sender: str, text: str = "on it", reply_to: int | None = None) -> dict[str, Any]:
    data = {"action": "speak", "sender": sender, "text": text, "reply_to": reply_to}
    return {"content": [{"type": "tool_use", "name": "speak", "input": data}]}


PASS = {"content": [{"type": "tool_use", "name": "speak", "input": {"action": "pass", "sender": "Alice", "text": "", "reply_to": None}}]}


class StubClient:
    """messages.create(**params): records each call and answers from `script(params)`."""

    def __init__(self, script: Callable[[dict[str, Any]], Any] | None = None, latency: float = 0.0) -> None:
        self.script = script or (lambda params: speak(params["tools"][0]["input_schema"]["properties"]["sender"]["enum"][0]))
        self.latency = latency
        self.calls: list[dict[str, Any]] = []
        self.times: list[float] = []
        self.active = 0
        self.max_active = 0
        self.messages = self

    async def create(self, **params: Any) -> Any:
        self.calls.append(params)
        self.times.append(asyncio.get_running_loop().time())
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.latency:
                await asyncio.sleep(self.latency)
            out = self.script(params)
            if isinstance(out, BaseException):
                raise out
            return out
        finally:
            self.active -= 1


def allowed(params: dict[str, Any]) -> tuple[list[str], list[str]]:
    props = params["tools"][0]["input_schema"]["properties"]
    return props["sender"]["enum"], props["action"]["enum"]


def senders(rt: Any) -> list[str]:
    return [m.sender for _, m in sorted(rt.state.messages.items())]


def start(engine: Any, client: StubClient, level: str) -> tuple[Any, CoworkerSim]:
    rt = engine.create_chat(mode="mock")
    rt.coworkers = CoworkerSim(rt, client, "stub-model", rng=random.Random(7))
    rt.coworkers.set_activity(level)
    return rt, rt.coworkers


# ---- pure trigger logic ----


def test_addressed_name_extraction():
    assert mentioned_names("@bob and @Carol, also @BOB again; not bob, not @bobby, not @agent or @User") == ["Bob", "Carol"]
    assert mentioned_names("morning all") == []
    assert mentioned_names("@Chorus and @agent, ask @dave") == ["Dave"]  # the assistant is not a co-worker
    tr = Trace()
    m1 = tr.msg("Bob", "funding looks rich")
    m2 = tr.msg("User", "why?", reply_to=m1.seq)
    m3 = tr.msg("User", "@Alice @bob thoughts?", reply_to=m1.seq)
    m4 = tr.msg("Bob", "@Bob note to self, @Dave fyi")
    m5 = tr.msg("User", "anyone?")
    assert addressed_names(m2, tr.state) == ["Bob"]  # a direct reply to Bob's message
    assert addressed_names(m3, tr.state) == ["Alice", "Bob"]
    assert addressed_names(m4, tr.state) == ["Dave"]  # nobody addresses themselves
    assert addressed_names(m5, tr.state) == []


def test_leading_name_addresses_a_coworker_without_the_at_sign():
    for text, want in [
        ("Alice please work on this", "Alice"),
        ("alice, can you check funding?", "Alice"),
        ("hey Bob what are you watching", "Bob"),
        ("Hi, carol: the note?", "Carol"),
        ("  thanks dave, got it", "Dave"),
        ("ok Bob: go", "Bob"),
        ("yo alice lunch?", "Alice"),
        ("Bob's numbers look off", None),
        ("Alice", None),
        ("Alice?", None),
        ("ask Alice about it", None),
        ("Alicea is a city", None),
        ("so hey Bob what's up", None),
        ("what is BTC at?", None),
    ]:
        assert leading_name(text) == want, text
    tr = Trace()
    m1 = tr.msg("User", "Alice please look into BTC funding this week")
    m2 = tr.msg("User", "hey bob, @Carol and @Bob: lunch?")
    m3 = tr.msg("Carol", "Dave can you settle the SOL ticket")  # only real people, a co-worker needs the @
    m4 = tr.msg("User", "Alice is out today", reply_to=m3.seq)
    assert addressed_names(m1, tr.state) == ["Alice"]
    assert addressed_names(m2, tr.state) == ["Carol", "Bob"]
    assert addressed_names(m3, tr.state) == []
    assert addressed_names(m4, tr.state) == ["Alice", "Carol"]
    (p,) = plans_for(m1, tr.state, "low")
    assert (p.kind, p.speakers, p.must_speak, p.announced) == ("addressed", ("Alice",), True, True)
    assert plans_for(m3, tr.state, "high") == []


def test_plans_per_level():
    tr = Trace()
    plain = tr.msg("User", "morning all, anything moving today?")
    to_bob = tr.msg("User", "@Bob what are you watching?")
    bob = tr.msg("Bob", "oi on eth mostly")
    bob_to_carol = tr.msg("Bob", "@Carol you seen this?")
    for level in ("off", "low"):
        assert plans_for(plain, tr.state, level) == []
        assert plans_for(bob, tr.state, level) == []
    assert plans_for(to_bob, tr.state, "off") == []
    (p,) = plans_for(to_bob, tr.state, "low")
    assert (p.kind, p.speakers, p.must_speak, p.trigger_seq) == ("addressed", ("Bob",), True, to_bob.seq)
    (p,) = plans_for(bob_to_carol, tr.state, "low")
    assert (p.speakers, p.must_speak) == (("Carol",), False)  # a colleague may leave it unanswered
    (p,) = plans_for(plain, tr.state, "high")
    assert (p.kind, p.speakers, p.must_speak) == ("open", cw.NAMES, False)
    assert plans_for(bob, tr.state, "high") == []  # unaddressed co-worker talk waits for the idle timer
    assert [p.kind for p in plans_for(to_bob, tr.state, "high")] == ["addressed"]


def test_prompt_and_tool_shape():
    async def body(engine):
        client = StubClient()
        rt, _sim = start(engine, client, "low")
        rt.post_message("User", "@Carol what's in the note today?")
        await asyncio.sleep(10)
        return client.calls[0]

    params = with_engine(body)
    assert params["model"] == "stub-model" and params["thinking"] == {"type": "disabled"}
    assert params["tool_choice"] == {"type": "tool", "name": "speak", "disable_parallel_tool_use": True}
    assert "temperature" not in params
    system = params["system"][0]["text"]
    for needle in ("Alice", "Bob", "Carol", "Dave", "named Chorus", "@Chorus", "@agent is an accepted alias", "@User", "never as Chorus", "pass"):
        assert needle in system
    assert "medium" not in system
    user = params["messages"][0]["content"]
    assert "[1] User: @Carol what's in the note today?" in user and "Activity level: low" in user
    assert "Only Carol may speak" in user


# ---- the loop ----


def test_low_speaks_only_when_mentioned_or_replied_to():
    async def body(engine):
        client = StubClient()
        rt, _sim = start(engine, client, "low")
        rt.post_message("User", "morning all, anything moving today?")
        rt.post_message("User", "what's ETH at?")
        await asyncio.sleep(600)
        assert client.calls == [] and senders(rt)[:2] == ["User", "User"]  # the model is not even called
        m = rt.post_message("User", "@Bob what are you watching?")
        await asyncio.sleep(0.5)
        assert client.calls == []  # a human-like delay first
        await asyncio.sleep(30)
        assert len(client.calls) == 1 and allowed(client.calls[0]) == (["Bob"], ["speak"])
        bob = [x for x in rt.state.messages.values() if x.sender == "Bob"]
        assert len(bob) == 1 and bob[0].seq > m.seq
        await asyncio.sleep(600)
        assert len(client.calls) == 1  # Bob's own message wakes nobody
        rt.post_message("User", "and why?", reply_to=bob[0].seq)
        await asyncio.sleep(30)
        assert len(client.calls) == 2 and allowed(client.calls[1]) == (["Bob"], ["speak"])
        rt.post_message("User", "@alice @Dave lunch?")
        await asyncio.sleep(30)
        assert [allowed(c)[0] for c in client.calls[2:]] == [["Alice"], ["Dave"]]
        return client.max_active

    assert with_engine(body) == 1


def test_serial_no_overlapping_calls():
    async def body(engine):
        client = StubClient(latency=7.0)
        rt, _sim = start(engine, client, "high")
        for i in range(6):
            rt.post_message("User", f"@Alice @Bob @Carol @Dave ping {i}")
            await asyncio.sleep(1.0)
        await asyncio.sleep(200)
        return client, rt

    client, _rt = with_engine(body)
    assert len(client.calls) >= 8 and client.max_active == 1
    gaps = [b - a for a, b in zip(client.times, client.times[1:])]
    assert min(gaps) >= 7.0  # a call starts only after the previous one returned


def test_high_idles_and_budget_of_40_then_quiet_until_user_speaks():
    async def body(engine):
        client = StubClient(lambda p: speak("Alice", "anyone looked at basis today"))
        rt, sim = start(engine, client, "high")
        await asyncio.sleep(25)
        assert len(client.calls) >= 1  # the idle timer alone starts the chatter
        rt.post_message("User", "morning all")
        await asyncio.sleep(5000)
        n_calls = len(client.calls)
        tail = senders(rt)[senders(rt).index("User") + 1 :]
        assert tail == ["Alice"] * cw.BUDGET
        await asyncio.sleep(5000)
        assert len(client.calls) == n_calls and sim.running  # quiet, not dead
        rt.post_message("User", "still here")
        await asyncio.sleep(100)
        assert len(client.calls) > n_calls and senders(rt)[-1] == "Alice"
        gaps = [b - a for a, b in zip(client.times[2:20], client.times[3:21])]
        return gaps

    gaps = with_engine(body)
    lo, hi = cw.IDLE_S["high"]
    assert all(lo <= g <= hi + cw.TYPING_S + 0.01 for g in gaps), gaps


def test_pass_posts_nothing():
    async def body(engine):
        client = StubClient(lambda p: PASS)
        rt, _sim = start(engine, client, "high")
        rt.post_message("User", "morning")
        await asyncio.sleep(120)
        return len(client.calls), senders(rt)

    calls, who = with_engine(body)
    assert calls >= 5 and who == ["User"]


def test_level_change_and_stop():
    async def body(engine):
        client = StubClient(latency=3.0)
        rt, sim = start(engine, client, "high")
        await asyncio.sleep(100)
        n = len(client.calls)
        assert n >= 3 and sim.running
        sim.set_activity("low")
        await asyncio.sleep(10)  # at most a call already in flight finishes
        n = len(client.calls)
        await asyncio.sleep(500)
        assert len(client.calls) == n and sim.running and sim.activity == "low"
        sim.set_activity("high")
        await asyncio.sleep(60)
        assert len(client.calls) > n
        # 'off' while a call is in flight: the call is cancelled and nothing is posted
        sim.set_activity("low")
        await asyncio.sleep(20)
        rt.post_message("User", "@Dave you there?")
        await asyncio.sleep(4.2)  # the delay is at most 4 s and the call takes 3 s
        assert client.active == 1
        posted = len(rt.state.messages)
        sim.set_activity("off")
        await asyncio.sleep(0)
        await asyncio.sleep(300)
        n = len(client.calls)
        assert client.active == 0 and not sim.running and len(rt.state.messages) == posted
        rt.post_message("User", "@Bob hello?")
        await asyncio.sleep(300)
        assert len(client.calls) == n
        sim.set_activity("low")  # and back on
        rt.post_message("User", "@Bob hello again?")
        await asyncio.sleep(30)
        assert len(client.calls) == n + 1 and senders(rt)[-1] == "Bob"
        await sim.stop()
        assert not sim.running and sim.activity == "off"
        try:
            sim.set_activity("medium")
        except ValueError:
            return True
        return False

    assert with_engine(body) is True


def test_error_backoff_does_not_crash():
    async def body(engine):
        fails = {"left": 8}

        def script(params):
            if fails["left"] > 0:
                fails["left"] -= 1
                return RuntimeError("boom")
            return speak("Bob", "back")

        client = StubClient(script)
        rt, sim = start(engine, client, "high")
        await asyncio.sleep(2000)
        assert sim.running and sim.failures == 0
        assert "Bob" in senders(rt)
        return [round(b - a) for a, b in zip(client.times, client.times[1:9])]

    gaps = with_engine(body)
    # the pause after the nth consecutive failure is at least 2, 4, 8 ... capped at 60 s
    for gap, floor in zip(gaps, [2, 4, 8, 16, 32, 60, 60, 60]):
        assert floor <= gap <= floor + 21, gaps


def test_engine_shutdown_and_close_chat_stop_the_sim():
    async def body(engine):
        client = StubClient(latency=2.0)
        rt, sim = start(engine, client, "high")
        _rt2, sim2 = start(engine, StubClient(), "high")
        rt.post_message("User", "@agent what's ETH at?")
        await asyncio.sleep(40)
        assert await engine.close_chat(rt.chat_id) is True
        assert await engine.close_chat(rt.chat_id) is False
        n, posted = len(client.calls), len(rt.state.messages)
        assert not sim.running and all(t.done() for t in rt.tasks()) and rt.chat_id not in engine.chats
        await asyncio.sleep(500)
        assert len(client.calls) == n and len(rt.state.messages) == posted
        assert sim2.running
        await engine.shutdown(close_db=False)
        return sim2.running

    assert with_engine(body) is False


# ---- "is typing" frames ----


def record(engine: Any, rt: Any) -> list[tuple[float, str, str]]:
    """A timeline of (t, what, who): typing 'on'/'off' frames and 'msg' for each logged message."""
    loop = asyncio.get_running_loop()
    out: list[tuple[float, str, str]] = []

    def on_frame(f: dict[str, Any]) -> None:
        assert f["type"] == "typing" and set(f) == {"type", "sender", "on"} and isinstance(f["on"], bool)
        out.append((round(loop.time(), 3), "on" if f["on"] else "off", f["sender"]))

    def on_event(e: Any) -> None:
        if e.type == "message_logged":
            out.append((round(loop.time(), 3), "msg", e.payload.message.sender))

    engine.subscribe_frames(on_frame, rt.chat_id)
    engine.subscribe(on_event, rt.chat_id)
    return out


def marks(tl: list[tuple[float, str, str]]) -> list[tuple[str, str]]:
    return [(what, who) for _, what, who in tl]


def test_typing_starts_when_an_addressed_message_is_picked_up_and_ends_with_the_post():
    async def body(engine):
        client = StubClient(latency=5.0)
        rt, sim = start(engine, client, "low")
        tl = record(engine, rt)
        t0 = asyncio.get_running_loop().time()
        rt.post_message("User", "Alice please look into BTC funding this week")  # no @ needed
        await asyncio.sleep(0.01)
        # at once: before the human-like delay and before the model is called
        assert marks(tl) == [("msg", "User"), ("on", "Alice")] and client.calls == []
        assert tl[1][0] - t0 <= 0.01
        await asyncio.sleep(4.5)
        assert client.active == 1 and marks(tl)[-1] == ("on", "Alice")  # still typing through the call
        await asyncio.sleep(30)
        assert marks(tl) == [("msg", "User"), ("on", "Alice"), ("msg", "Alice"), ("off", "Alice")]
        assert tl[2][0] == tl[3][0] and sim._typing == set()
        return tl[2][0] - t0

    assert 6.5 <= with_engine(body) <= 9.0  # delay of 1.5 to 4 s, a 5 s call, no extra typing pause


def test_typing_for_a_second_persona_starts_while_another_call_is_in_flight():
    async def body(engine):
        client = StubClient(latency=10.0)
        rt, _sim = start(engine, client, "low")
        tl = record(engine, rt)
        rt.post_message("User", "@Alice thoughts?")
        await asyncio.sleep(6)
        assert client.active == 1
        t1 = asyncio.get_running_loop().time()
        rt.post_message("User", "hey Bob, and you?")
        rt.post_message("User", "@Alice one more thing")  # Alice is due again after her first answer
        await asyncio.sleep(0.01)
        assert [x for x in tl if x[0] >= t1][-1][1:] == ("on", "Bob") and client.active == 1
        await asyncio.sleep(100)
        return marks(tl)

    assert with_engine(body) == [
        ("msg", "User"), ("on", "Alice"),
        ("msg", "User"), ("msg", "User"), ("on", "Bob"),  # both posted in one step, then picked up
        ("msg", "Alice"), ("on", "Alice"),  # posted, and still typing for the newer message
        ("msg", "Bob"), ("off", "Bob"),
        ("msg", "Alice"), ("off", "Alice"),
    ]


def test_open_call_types_only_once_the_speaker_is_known_and_a_pass_types_nothing():
    async def body(engine):
        client = StubClient(lambda p: speak("Dave", "settling the sol ticket now"), latency=2.0)
        rt, sim = start(engine, client, "high")
        tl = record(engine, rt)
        rt.post_message("User", "morning all")
        await asyncio.sleep(1.5 + 2.0 - 0.1)
        assert marks(tl) == [("msg", "User")]  # nobody is known to speak before the model returns
        await asyncio.sleep(4.0 + cw.TYPING_S + 0.2)
        first = list(tl)
        sim.set_activity("off")
        await asyncio.sleep(1)
        tl.clear()
        client.script = lambda p: PASS
        sim.set_activity("high")
        rt.post_message("User", "anyone?")
        await asyncio.sleep(60)
        return first, marks(tl)

    first, after = with_engine(body)
    assert marks(first)[:4] == [("msg", "User"), ("on", "Dave"), ("msg", "Dave"), ("off", "Dave")]
    assert first[2][0] - first[1][0] == cw.TYPING_S
    assert after == [("msg", "User")]


def test_typing_ends_when_the_persona_will_not_speak():
    async def body(engine):
        out = {}
        # an unusable answer (a pass where the persona had to speak)
        client = StubClient(lambda p: PASS)
        rt, sim = start(engine, client, "low")
        tl = record(engine, rt)
        rt.post_message("User", "@Alice you there?")
        await asyncio.sleep(30)
        out["pass"] = marks(tl)

        # the call fails for good: off after the last attempt, before its back-off pause
        tl.clear()
        client.script = lambda p: RuntimeError("boom")
        n = len(client.calls)
        rt.post_message("User", "Bob, numbers?")
        await asyncio.sleep(0.01)
        assert marks(tl) == [("msg", "User"), ("on", "Bob")]
        await asyncio.sleep(300)
        assert len(client.calls) == n + cw.MAX_ATTEMPTS
        out["error"] = marks(tl)
        assert tl[-1][0] == round(client.times[-1], 3)

        # switched off (or stopped) while typing, during the delay and during the call
        client.script, client.latency = (lambda p: speak("Carol")), 50.0
        for wait in (0.5, 6.0):
            tl.clear()
            sim.set_activity("low")
            rt.post_message("User", "carol: the note?")
            await asyncio.sleep(wait)
            assert marks(tl) == [("msg", "User"), ("on", "Carol")]
            if wait < 1:
                sim.set_activity("off")
            else:
                await sim.stop()
            await asyncio.sleep(100)
            out[f"off {wait}"] = marks(tl)
        assert sim._typing == set()

        # the chat is closed while a persona is typing
        tl.clear()
        sim.set_activity("low")
        rt.post_message("User", "@Dave ping")
        await asyncio.sleep(0.5)
        await engine.close_chat(rt.chat_id)
        out["closed"] = marks(tl)
        return out

    out = with_engine(body)
    assert out["pass"] == [("msg", "User"), ("on", "Alice"), ("off", "Alice")]
    assert out["error"] == [("msg", "User"), ("on", "Bob"), ("off", "Bob")]
    assert out["off 0.5"] == out["off 6.0"] == [("msg", "User"), ("on", "Carol"), ("off", "Carol")]
    assert out["closed"] == [("msg", "User"), ("on", "Dave"), ("off", "Dave")]


# ---- the API ----


def make_client(tmp_path, stub: StubClient | None) -> TestClient:
    app = create_app(
        sim_settings(), db_path=":memory:", probe_live=False, static_dir=tmp_path / "no-static",
        traces_dir=tmp_path, ping_s=0.2,
    )
    client = TestClient(app)
    client.__enter__()
    if stub is not None:  # live mode as after a passing probe, with a stub model client
        srv = app.state.server
        srv.kit = LiveKit(srv.settings, stub, None)  # type: ignore[arg-type]
        srv.live_status = live_mod.LiveStatus(True, "stub")
    return client


def test_api_unavailable_without_live(tmp_path):
    c = make_client(tmp_path, None)
    try:
        cfg = c.get("/api/config").json()
        assert cfg["coworkers_available"] is False and cfg["coworker_model"] == "claude-haiku-5-5"
        r = c.post("/api/chats", json={"mode": "mock", "coworkers": "high"})
        assert r.status_code == 409 and "detail" in r.json()
        assert c.post("/api/chats", json={"mode": "mock", "coworkers": "medium"}).status_code == 400
        chat_id = c.post("/api/chats", json={"mode": "mock"}).json()["chat_id"]
        assert c.get(f"/api/chats/{chat_id}/coworkers").json() == {
            "activity": "off", "names": ["Alice", "Bob", "Carol", "Dave"], "available": False,
        }
        assert c.put(f"/api/chats/{chat_id}/coworkers", json={"activity": "low"}).status_code == 409
        r = c.put(f"/api/chats/{chat_id}/coworkers", json={"activity": "off"})
        assert r.status_code == 200 and r.json()["activity"] == "off"
        assert c.put(f"/api/chats/{chat_id}/coworkers", json={"activity": "medium"}).status_code == 400
        assert c.get("/api/chats/nope/coworkers").status_code == 404
        assert c.delete("/api/chats/nope").status_code == 404
    finally:
        c.__exit__(None, None, None)


def test_api_shapes_and_delete_stops_everything(tmp_path):
    stub = StubClient(lambda p: PASS)
    c = make_client(tmp_path, stub)
    try:
        assert c.get("/api/config").json()["coworkers_available"] is True
        r = c.post("/api/chats", json={"mode": "mock", "coworkers": "high"})
        assert r.status_code == 201 and set(r.json()) == {"chat_id"}
        chat_id = r.json()["chat_id"]
        url = f"/api/chats/{chat_id}/coworkers"
        want = {"activity": "high", "names": ["Alice", "Bob", "Carol", "Dave"], "available": True}
        assert c.get(url).json() == want
        rt = c.app.state.server.engine.chats[chat_id]
        sim = rt.coworkers
        assert sim.running
        assert c.put(url, json={"activity": "low"}).json() == {**want, "activity": "low"}
        assert sim.running and sim.activity == "low"
        assert c.put(url, json={"activity": "off"}).json() == {**want, "activity": "off"}
        assert c.put(url, json={"activity": "high"}).json() == want
        assert c.post(f"/api/chats/{chat_id}/messages", json={"sender": "User", "text": "@agent what's ETH at?"}).status_code == 201
        assert any(not t.done() for t in rt.tasks())

        r = c.delete(f"/api/chats/{chat_id}")
        assert r.status_code == 204 and r.content == b""
        assert not sim.running and all(t.done() for t in rt.tasks()) and rt.closed
        r = c.post(f"/api/chats/{chat_id}/messages", json={"sender": "User", "text": "hello?"})
        assert r.status_code == 404
        assert c.get(url).status_code == 404 and c.delete(f"/api/chats/{chat_id}").status_code == 404
        # a second chat defaults to off and starts lazily
        other = c.post("/api/chats", json={"mode": "mock"}).json()["chat_id"]
        assert c.get(f"/api/chats/{other}/coworkers").json() == {**want, "activity": "off"}
    finally:
        c.__exit__(None, None, None)


def test_typing_frame_precedes_the_message(tmp_path, monkeypatch):
    monkeypatch.setattr(cw, "REPLY_DELAY_S", (0.01, 0.02))
    monkeypatch.setattr(cw, "TYPING_S", 0.05)
    c = make_client(tmp_path, StubClient())
    try:
        chat_id = c.post("/api/chats", json={"mode": "mock", "coworkers": "low"}).json()["chat_id"]
        with c.websocket_connect(f"/ws/chats/{chat_id}?since=0") as ws:
            c.post(f"/api/chats/{chat_id}/messages", json={"sender": "User", "text": "@Carol morning"})
            frames = []
            for _ in range(200):
                f = ws.receive_json()
                frames.append(f)
                if f.get("type") == "message_logged" and f["payload"]["message"]["sender"] == "Carol":
                    break
            frames.append(ws.receive_json())  # the off frame follows the message
        typing = [i for i, f in enumerate(frames) if f.get("type") == "typing"]
        assert [frames[i] for i in typing] == [
            {"type": "typing", "sender": "Carol", "on": True},
            {"type": "typing", "sender": "Carol", "on": False},
        ]
        logged = [i for i, f in enumerate(frames) if f.get("type") == "message_logged"]
        assert logged[0] < typing[0] < logged[-1] < typing[1]  # User's message, on, Carol's message, off
    finally:
        c.__exit__(None, None, None)


def test_a_thread_reply_is_broadcast_only_when_the_model_says_so_and_there_is_a_reply_to():
    plan = cw.Plan("open", cw.NAMES)
    tool = cw.speak_tool(plan)["input_schema"]
    assert tool["properties"]["broadcast"]["type"] == "boolean" and "broadcast" in tool["required"]

    def line(**extra: Any) -> Any:
        data = {"action": "speak", "sender": "Alice", "text": "hi", "reply_to": None, **extra}
        return cw.parse_line({"content": [{"type": "tool_use", "name": "speak", "input": data}]}, plan)

    assert line().broadcast is False  # an older or sloppy answer: the default
    assert line(reply_to=3).broadcast is False
    assert line(reply_to=3, broadcast=True) == cw.Line("Alice", "hi", 3, True)
    assert line(broadcast=True).broadcast is False  # not a thread reply: nothing to broadcast
    assert line(reply_to=3, broadcast="yes").broadcast is False


def test_the_transcript_marks_thread_replies_and_broadcasts():
    from chorus.state import ChatState, Message

    st = ChatState(chat_id="c")
    st.messages[1] = Message(chat_id="c", seq=1, sender="User", text="lunch?")
    st.messages[2] = Message(chat_id="c", seq=2, sender="Bob", text="yes", reply_to=1)
    st.messages[3] = Message(chat_id="c", seq=3, sender="Carol", text="12:30 all", reply_to=1, broadcast=True)
    assert cw.render_transcript(st).splitlines() == [
        "[1] User: lunch?",
        "[2] Bob (reply to 1): yes",
        "[3] Carol (reply to 1, also sent to the channel): 12:30 all",
    ]
