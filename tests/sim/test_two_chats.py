"""Two chats at once (spec 8.6): the same burst in both; neither references the other."""
from __future__ import annotations

import json

from chorus.scenarios import load_scenario, parse_scenario
from chorus.sim import invariants, runner
from tests.helpers import strip


def two_chat_burst():
    burst = load_scenario("burst")
    chats, work = [], {}
    for chat_id, prefix in (("north", "n"), ("south", "s")):
        msgs = []
        for m in burst.messages:
            d = m.model_dump(by_alias=True, exclude_defaults=True)
            d["id"] = prefix + m.id
            msgs.append(d)
            work[prefix + m.id] = burst.mock.work[m.id].model_dump()
        chats.append({"id": chat_id, "messages": msgs})
    return parse_scenario({"name": "two_chats", "people": burst.people, "chats": chats, "mock": {"work": work}})


def test_two_chats_do_not_interfere():
    scenario = two_chat_burst()
    result = runner.run_scenario(scenario)
    assert result.finished_reason == "quiescent"
    violations = invariants.check(result.events, "sim", scenario, result.bindings)
    assert violations == [], "\n".join(str(v) for v in violations)

    by_chat = {"north": [], "south": []}
    for e in result.events:
        by_chat[e.chat_id].append(e)
        other = "south" if e.chat_id == "north" else "north"
        payload = json.dumps(e.payload.model_dump(exclude={"config"}))
        assert f'"{other}' not in payload and f"{other}:" not in payload, f"event {e.eid} references {other}"
    assert len(by_chat["north"]) == len(by_chat["south"]) > 0

    # Each chat, taken alone, passes the checker and has the single-chat shape.
    single = runner.run_scenario("burst")
    for events in by_chat.values():
        assert invariants.check(events, "sim", scenario, result.bindings) == []
        # Same events at the same times as the single-chat run. (Order within one instant may
        # differ: the model-call permits are global, the only thing the chats share.)
        assert sorted((e.t, e.type) for e in events) == sorted((e.t, e.type) for e in single.events)
        replies = [(e.t, e.payload.message.request_id.split(":")[1], e.payload.message.text) for e in events if e.type == "reply_posted"]
        assert replies == [
            (e.t, e.payload.message.request_id.split(":")[1], e.payload.message.text)
            for e in single.events if e.type == "reply_posted"
        ]
        seqs = [e.payload.message.seq for e in events if e.type in ("message_logged", "reply_posted")]
        assert seqs == list(range(1, 17))
        assert [e.payload.agent.id for e in events if e.type == "agent_spawned"] == [f"A{i}" for i in range(1, 9)]

    # Event ids are global and strictly increasing across both chats.
    eids = [e.eid for e in result.events]
    assert eids == sorted(set(eids))


def test_two_chats_are_deterministic():
    scenario = two_chat_burst()
    assert strip(runner.run(scenario)) == strip(runner.run(scenario))
