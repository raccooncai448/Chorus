"""Scenario YAML schema and binding (spec 10.1)."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from chorus.scenarios import SCENARIO_DIR, ScenarioBinding, list_scenarios, load_scenario, parse_scenario
from chorus.state import Message

BASE = {
    "name": "x",
    "messages": [
        {"id": "m1", "at": 0.0, "from": "Alice", "text": "@agent a", "expect": {"kind": "NEW"}},
        {"id": "m2", "at": 1.0, "from": "Bob", "text": "b", "reply_to": "m1", "expect": {"kind": "AMEND", "target": "m1"}},
    ],
}


def variant(**changes):
    d = {**BASE, **changes}
    return d


def test_worked_example_parses_with_every_field():
    s = load_scenario("worked_example")
    assert s.people == ["Alice", "Bob", "Carol"] and s.overrides == {"KEEP_ALIVE_S": 60}
    assert s.live.router == "live" and s.live.overrides == {"TOOL_LATENCY_SCALE": 2.0, "SUBMIT_DELAY_S": 1.5}
    m4 = s.messages[3]
    assert (m4.sender, m4.at, m4.expect.kind, m4.expect.target, m4.expect.confidence) == ("Alice", 4.0, "AMEND", "m1", 1.0)
    assert (m4.live_after.event, m4.live_after.request, m4.live_after.nth, m4.live_after.delay) == ("tool_started", "m1", 1, 0.5)
    assert s.messages[5].reply_to == "m1"
    assert s.mock.router_latency_by_message == {"m6": 0.2}
    assert s.script("m1").steps == [4.6, 4.6] and s.script("m1").refold_steps == [4.9]
    assert s.script("m2").refold_steps == [1.0] and s.script("m3").steps == [2.0]  # the default script
    assert len(s.assertions) == 8 and s.kills == [] and s.expect_failures == []
    assert s.duration_s == 25.0
    assert s.time_cap() == pytest.approx(25.0 + (4.6 + 4.6 + 4.9) + 3.0 + 3.0 + 4 * 3.0 + 60.0)
    assert load_scenario(str(SCENARIO_DIR / "worked_example.yaml")).name == "worked_example"
    assert "worked_example" in list_scenarios() and len(list_scenarios()) >= 16


@pytest.mark.parametrize(
    "bad",
    [
        variant(surprise=1),
        variant(messages=[{**BASE["messages"][0], "colour": "red"}]),
        variant(messages=[{**BASE["messages"][0], "expect": {"kind": "NEW", "sure": True}}]),
        variant(messages=[{**BASE["messages"][0], "expect": {"kind": "MAYBE"}}]),
        variant(messages=[BASE["messages"][0], BASE["messages"][0]]),  # duplicate id
        variant(messages=[{**BASE["messages"][1]}]),  # reply_to and target name a later/unknown message
        variant(overrides={"NOT_A_SETTING": 1}),
        variant(live={"router": "psychic"}),
        variant(live={"overrides": {"NOPE": 1}}),
        variant(kills=[{"at": 1.0, "request": "m9"}]),
        variant(expect_failures=["m9"]),
        variant(mock={"work": {"m9": {"steps": [1.0]}}}),
        variant(mock={"work": {"m1": {"steps": [1.0], "speed": 2}}}),
        variant(mock={"latency": 1}),
        variant(assertions=[{"type": "reply_count", "request": "m9", "count": 1}]),
        variant(assertions=[{"type": "reply_count", "request": "m1", "count": 1, "extra": 1}]),
        variant(assertions=[{"type": "telepathy"}]),
        variant(chats=[{"id": "a", "messages": BASE["messages"]}]),  # both messages and chats
        {"name": "empty"},
    ],
)
def test_invalid_scenarios_are_rejected(bad):
    with pytest.raises(ValidationError):
        parse_scenario(bad)


def test_chats_in_place_of_messages():
    s = parse_scenario(
        {
            "name": "two",
            "chats": [
                {"id": "a", "messages": [BASE["messages"][0]], "kills": [{"at": 1.0, "request": "m1"}]},
                {"id": "b", "messages": [{**BASE["messages"][0], "id": "n1"}]},
            ],
        }
    )
    assert [c.id for c in s.chat_specs()] == ["a", "b"] and [m.id for m in s.all_messages()] == ["m1", "n1"]
    assert s.duration_s == 1.0
    with pytest.raises(ValidationError):  # ids are unique across chats
        parse_scenario({"name": "two", "chats": [{"id": "a", "messages": [BASE["messages"][0]]}, {"id": "b", "messages": [BASE["messages"][0]]}]})


def test_yaml_round_trip():
    for name in list_scenarios():
        s = load_scenario(name)
        assert parse_scenario(s.to_yaml()).model_dump() == s.model_dump()


def test_binding():
    s = parse_scenario(
        variant(mock={"router_latency": 0.1, "router_latency_by_message": {"m2": 0.3}, "work": {"m1": {"steps": [9.0]}},
                      "oracle_overrides": {"m2": {"kind": "CANCEL", "target": "m1", "confidence": 0.5}}},
                expect_failures=["m1"])
    )
    b = ScenarioBinding(s, chat_id="chat7")
    assert b.label_for(1) is None and b.latency_for(1) == 0.1  # unbound: a typed message
    b.bind(1, "m1")
    assert b.label_for(1) == ("NEW", None, 1.0)
    assert b.label_for(3) is None
    assert b.request_id("m1") == "chat7:1" and b.request_id("m2") is None
    b.bind(3, "m2")
    assert b.label_for(3) == ("CANCEL", "chat7:1", 0.5)  # the oracle override wins in mock runs
    assert b.by_id["m2"].expect.kind == "AMEND"
    assert (b.latency_for(1), b.latency_for(3)) == (0.1, 0.3)
    assert b.script_for("chat7:1").steps == [9.0] and b.script_for("chat7:3").steps == [2.0]
    assert b.script_for("chat7:99").steps == [2.0]
    assert b.expected_failures() == ["chat7:1"]
    assert (b.seq_of("m2"), b.mid_of(3), b.mid_of_request("chat7:3"), b.unbound()) == (3, "m2", "m2", [])


def test_binding_from_messages():
    s = parse_scenario(BASE)
    b = ScenarioBinding(s, chat_id="c")
    msgs = [
        Message(chat_id="c", seq=1, sender="Alice", text="@agent a"),
        Message(chat_id="c", seq=2, sender="agent", is_agent=True, text="b"),
        Message(chat_id="c", seq=3, sender="Zed", text="typed by hand"),
        Message(chat_id="c", seq=4, sender="Bob", text="b"),
    ]
    b.bind_from_messages(msgs)
    assert (b.seq_of("m1"), b.seq_of("m2"), b.mid_of(3)) == (1, 4, None)
