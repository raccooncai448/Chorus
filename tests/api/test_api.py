"""API tests (spec 8.6): the real app, the real engine, the real clock, mock brains."""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from chorus import events
from chorus.api.app import create_app
from chorus.config import sim_settings
from chorus.scenarios import load_scenario
from chorus.sim import invariants

from .conftest import read_until


def new_chat(client, **body) -> str:
    r = client.post("/api/chats", json={"mode": "mock", **body})
    assert r.status_code == 201, r.text
    return r.json()["chat_id"]


def is_type(*types):
    return lambda e: e["type"] in types


def test_config_reports_mock_only(client):
    body = client.get("/api/config").json()
    assert body["live_available"] is False
    assert body["router_model"] == "claude-haiku-5-5" and body["agent_model"] == "claude-sonnet-5-5"
    assert body["defaults"]["KEEP_ALIVE_S"] == 120 and body["defaults"]["MAX_ACTIVE_THREADS_PER_CHAT"] == 8
    assert "ANTHROPIC_API_KEY" not in json.dumps(body)


def test_post_a_message_and_read_it_back_over_the_websocket(client):
    chat_id = new_chat(client)
    with client.websocket_connect(f"/ws/chats/{chat_id}?since=0") as ws:
        first = ws.receive_json()
        assert first["type"] == "run_started" and first["payload"]["mode"] == "mock"
        r = client.post(f"/api/chats/{chat_id}/messages", json={"sender": "Alice", "text": "@agent what's ETH at?"})
        assert r.status_code == 201
        posted = r.json()
        got = read_until(ws, is_type("reply_posted"))
    logged = next(e for e in got if e["type"] == "message_logged")
    assert logged["eid"] == posted["eid"] and logged["payload"]["message"]["seq"] == posted["seq"] == 1
    assert logged["payload"]["message"]["text"] == "@agent what's ETH at?"
    classified = next(e for e in got if e["type"] == "message_classified")
    assert classified["payload"]["method"] == "heuristic" and classified["payload"]["kind"] == "NEW"
    reply = got[-1]["payload"]
    assert reply["kind"] == "answer" and reply["message"]["reply_to"] == 1
    eids = [e["eid"] for e in got]
    assert eids == sorted(set(eids))
    # the same events over HTTP
    over_http = client.get(f"/api/chats/{chat_id}/events?since={first['eid']}").json()["events"]
    assert [e["eid"] for e in over_http][: len(got)] == eids
    assert over_http[: len(got)] == got


def test_reconnect_with_since_receives_no_duplicates(client):
    chat_id = new_chat(client)
    with client.websocket_connect(f"/ws/chats/{chat_id}?since=0") as ws:
        client.post(f"/api/chats/{chat_id}/messages", json={"sender": "Alice", "text": "@agent one"})
        seen = read_until(ws, is_type("request_created"))
    last = seen[-1]["eid"]
    client.post(f"/api/chats/{chat_id}/messages", json={"sender": "Bob", "text": "@agent two"})
    with client.websocket_connect(f"/ws/chats/{chat_id}?since={last}") as ws:
        rest = read_until(ws, lambda e: e["type"] == "reply_posted" and e["payload"]["message"]["reply_to"] == 2)
    assert all(e["eid"] > last for e in rest)
    eids = [e["eid"] for e in seen + rest]
    assert eids == sorted(set(eids)), "an event was delivered twice or out of order"
    everything = client.get(f"/api/chats/{chat_id}/events").json()["events"]
    upto = [e["eid"] for e in everything if e["eid"] <= eids[-1]]
    assert eids == upto, "an event was missed across the reconnect"


def test_websocket_pings_when_idle_and_rejects_unknown_chats(client):
    chat_id = new_chat(client)
    with client.websocket_connect(f"/ws/chats/{chat_id}?since=0") as ws:
        assert ws.receive_json()["type"] == "run_started"
        ping = ws.receive_json()  # nothing happens in the chat: the next frame is the ping
        assert ping["type"] == "ping" and "eid" not in ping
    with client.websocket_connect("/ws/chats/nope") as ws:
        closed = ws.receive()
        assert closed["type"] == "websocket.close" and closed["code"] == 4404


def test_run_a_scenario_end_to_end_in_mock_mode(client):
    scenarios = {s["name"]: s for s in client.get("/api/scenarios").json()}
    we = scenarios["worked_example"]
    assert set(we) == {
        "name", "description", "people", "duration_s", "live_ok",
    }
    assert we["people"] == ["Alice", "Bob", "Carol"] and we["duration_s"] == 25.0 and we["live_ok"] is True
    assert scenarios["deadline"]["live_ok"] is False

    r = client.post("/api/scenarios/worked_example/run", json={"mode": "mock", "speed": 16})
    assert r.status_code == 201
    chat_id = r.json()["chat_id"]
    with client.websocket_connect(f"/ws/chats/{chat_id}?since=0") as ws:
        got = read_until(ws, is_type("run_finished"))
    assert got[0]["type"] == "run_started" and got[0]["payload"]["scenario"] == "worked_example"
    assert got[0]["payload"]["config"]["KEEP_ALIVE_S"] == 60
    assert got[-1]["payload"]["reason"] == "quiescent"
    trace = [events.parse(e) for e in got]
    assert invariants.check(trace, "mock", load_scenario("worked_example")) == []
    humans = [e for e in got if e["type"] == "message_logged"]
    replies = [e["payload"] for e in got if e["type"] == "reply_posted"]
    stale = [e for e in got if e["type"] == "gate_verdict" and e["payload"]["verdict"] == "stale"]
    assert len(humans) == 7 and len(stale) == 1
    assert [p["kind"] for p in replies] == ["answer", "answer", "answer", "correction"]
    assert all(e["payload"]["method"] == "oracle" for e in got if e["type"] == "message_classified")
    final = replies[-1]["request"]
    assert final["version"] == final["emitted"] == 10

    # a typed message into the finished scenario chat still works (heuristic: no label)
    with client.websocket_connect(f"/ws/chats/{chat_id}?since={got[-1]['eid']}") as ws:
        client.post(f"/api/chats/{chat_id}/messages", json={"sender": "Dave", "text": "@agent and AVAX?"})
        more = read_until(ws, is_type("reply_posted"))
    assert next(e for e in more if e["type"] == "message_classified")["payload"]["method"] == "heuristic"
    assert more[-1]["payload"]["kind"] == "answer"


def test_serial_run_sets_one_work_slot(client):
    r = client.post("/api/scenarios/burst/run", json={"mode": "mock", "speed": 32, "serial": True})
    chat_id = r.json()["chat_id"]
    with client.websocket_connect(f"/ws/chats/{chat_id}") as ws:
        got = read_until(ws, is_type("run_finished"))
    assert got[0]["payload"]["config"]["MAX_ACTIVE_THREADS_PER_CHAT"] == 1
    trace = [events.parse(e) for e in got]
    assert invariants.check(trace, "mock", load_scenario("burst")) == []
    assert sum(e["type"] == "reply_posted" for e in got) == 8


def test_kill_endpoint_reseeds_and_answers_once(client):
    chat_id = new_chat(client)
    with client.websocket_connect(f"/ws/chats/{chat_id}") as ws:
        client.post(f"/api/chats/{chat_id}/messages", json={"sender": "Alice", "text": "@agent slow one"})
        got = read_until(ws, is_type("tool_started"))
        agent_id = got[-1]["payload"]["agent_id"]
        assert client.post(f"/api/chats/{chat_id}/agents/{agent_id}/kill").status_code == 204
        got += read_until(ws, is_type("reply_posted"))
    types = [e["type"] for e in got]
    assert "agent_crashed" in types and "request_restarted" in types
    spawned = [e["payload"] for e in got if e["type"] == "agent_spawned"]
    assert len(spawned) == 2 and spawned[1]["seeded"] is True
    assert sum(t == "reply_posted" for t in types) == 1
    assert got[-1]["payload"]["request"]["restarts"] == 1
    assert invariants.check([events.parse(e) for e in got], "mock") == []
    # killing it again: there is no such running agent
    r = client.post(f"/api/chats/{chat_id}/agents/{agent_id}/kill")
    assert r.status_code == 404 and isinstance(r.json()["detail"], str)
    assert client.post(f"/api/chats/{chat_id}/agents/A99/kill").status_code == 404
    assert client.post("/api/chats/nope/agents/A1/kill").status_code == 404


def test_errors_are_4xx_with_a_string_detail(client):
    chat_id = new_chat(client)
    cases = [
        ("post", f"/api/chats/{chat_id}/messages", {"sender": "Alice", "text": "hi", "reply_to": 99}, 400),
        ("post", f"/api/chats/{chat_id}/messages", {"sender": "agent", "text": "hi"}, 400),
        ("post", f"/api/chats/{chat_id}/messages", {"sender": "Alice"}, 400),
        ("post", f"/api/chats/{chat_id}/messages", {"sender": "Alice", "text": ""}, 400),
        ("post", "/api/chats/nope/messages", {"sender": "Alice", "text": "hi"}, 404),
        ("get", "/api/chats/nope/events", None, 404),
        ("post", "/api/chats", {"mode": "mock", "overrides": {"NOPE": 1}}, 400),
        ("post", "/api/chats", {"mode": "banana"}, 400),
        ("post", "/api/chats", {"mode": "live"}, 409),
        ("post", "/api/scenarios/worked_example/run", {"mode": "live"}, 409),
        ("post", "/api/scenarios/deadline/run", {"mode": "live"}, 400),
        ("post", "/api/scenarios/nope/run", {"mode": "mock"}, 404),
        ("post", "/api/scenarios/burst/run", {"mode": "mock", "speed": 0}, 400),
        ("get", "/api/traces/nope", None, 404),
        ("get", "/api/nope", None, 404),
    ]
    for method, path, body, status in cases:
        r = client.post(path, json=body) if method == "post" else client.get(path)
        assert r.status_code == status, (path, body, r.text)
        assert isinstance(r.json()["detail"], str) and r.json()["detail"], (path, r.text)
    # nothing was logged by the rejected messages
    assert [e["type"] for e in client.get(f"/api/chats/{chat_id}/events").json()["events"]] == ["run_started"]


def test_chat_overrides_apply(client):
    chat_id = new_chat(client, overrides={"MAX_ACTIVE_THREADS_PER_CHAT": 2})
    started = client.get(f"/api/chats/{chat_id}/events").json()["events"][0]
    assert started["payload"]["config"]["MAX_ACTIVE_THREADS_PER_CHAT"] == 2


def test_traces_are_listed_and_served(client, traces_dir):
    assert client.get("/api/traces").json() == []
    r = client.post("/api/scenarios/stale_race/run", json={"mode": "mock", "speed": 16})
    with client.websocket_connect(f"/ws/chats/{r.json()['chat_id']}") as ws:
        got = read_until(ws, is_type("run_finished"))
    (traces_dir / "stale_race.mock.jsonl").write_text("".join(json.dumps(e) + "\n" for e in got))
    listed = client.get("/api/traces").json()
    assert listed == [
        {
            "name": "stale_race.mock", "scenario": "stale_race", "tag": "mock", "events": len(got),
            "duration_s": round(got[-1]["t"] - got[0]["t"], 3),
        }
    ]
    body = client.get("/api/traces/stale_race.mock").json()
    assert set(body) == {"name", "scenario", "tag", "events"}
    assert (body["name"], body["scenario"], body["tag"]) == ("stale_race.mock", "stale_race", "mock")
    assert body["events"] == got
    assert client.get("/api/traces/..%2Fsecrets").status_code == 404


def test_static_app_is_served_with_a_fallback(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>chorus</html>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    app = create_app(sim_settings(), db_path=":memory:", probe_live=False, static_dir=dist)
    with TestClient(app) as c:
        assert "chorus" in c.get("/").text
        assert c.get("/assets/app.js").text == "console.log(1)"
        assert "chorus" in c.get("/some/client/route").text
        assert c.get("/api/nope").status_code == 404
        assert c.get("/api/config").json()["live_available"] is False


def test_fresh_database_by_default_and_recovery_on_request(tmp_path):
    db = str(tmp_path / "chorus.db")
    kwargs = {"db_path": db, "probe_live": False, "static_dir": tmp_path / "none"}
    with TestClient(create_app(sim_settings(), **kwargs)) as c:
        chat_id = c.post("/api/chats", json={"mode": "mock"}).json()["chat_id"]
        c.post(f"/api/chats/{chat_id}/messages", json={"sender": "Alice", "text": "hello there"})
        before = c.get(f"/api/chats/{chat_id}/events").json()["events"]
    with TestClient(create_app(sim_settings(), recover=True, **kwargs)) as c:
        after = c.get(f"/api/chats/{chat_id}/events").json()["events"]
        assert after[: len(before)] == before
        r = c.post(f"/api/chats/{chat_id}/messages", json={"sender": "Alice", "text": "still here"})
        assert r.status_code == 201 and r.json()["seq"] == 2 and r.json()["eid"] > before[-1]["eid"]
    with TestClient(create_app(sim_settings(), recover=False, **kwargs)) as c:
        assert c.get(f"/api/chats/{chat_id}/events").status_code == 404


def test_a_thread_reply_can_be_broadcast_to_the_channel(client):
    chat_id = new_chat(client)
    post = lambda body: client.post(f"/api/chats/{chat_id}/messages", json=body)
    assert post({"sender": "Alice", "text": "lunch?"}).status_code == 201
    assert post({"sender": "Bob", "text": "yes", "reply_to": 1}).status_code == 201
    assert post({"sender": "Carol", "text": "everyone: 12:30", "reply_to": 1, "broadcast": True}).status_code == 201
    # without reply_to the flag means nothing and is dropped
    assert post({"sender": "Dave", "text": "ok", "broadcast": True}).status_code == 201
    assert post({"sender": "Dave", "text": "ok", "broadcast": "maybe"}).status_code == 400
    events = client.get(f"/api/chats/{chat_id}/events").json()["events"]
    logged = [e["payload"]["message"] for e in events if e["type"] == "message_logged"]
    assert [(m["seq"], m["reply_to"], m["broadcast"]) for m in logged] == [
        (1, None, False), (2, 1, False), (3, 1, True), (4, None, False),
    ]


def test_config_reports_market_data_and_sandbox_and_no_keys(client):
    body = client.get("/api/config").json()
    assert body["market_data"] == "none" and body["market_data_detail"]
    assert body["sandbox"] in ("seatbelt", "subprocess")
    assert "MASSIVE_API_KEY" not in json.dumps(body)
