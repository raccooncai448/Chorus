"""API tests (spec 8.6): the real app, the real engine, the real clock, mock brains."""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from chorus.api.app import create_app
from chorus.config import sim_settings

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


def test_traces_are_listed_and_need_live_mode(client):
    demos = client.get("/api/demos").json()["demos"]
    assert [d["name"] for d in demos] == [
        "test_basic_preemption", "test_tool_preemption", "test_parallel", "test_agent_communication", "test_non_thread",
    ]
    assert next(d for d in demos if d["name"] == "test_parallel")["steps"] == 50
    assert all(set(d) == {"name", "title", "description", "steps"} for d in demos)
    assert client.post("/api/demos/test_parallel/play").status_code == 409  # no live mode in tests
    assert client.post("/api/demos/nope/play").status_code == 404
    for gone in ("/api/scenarios", "/api/traces"):
        assert client.get(gone).status_code == 404
