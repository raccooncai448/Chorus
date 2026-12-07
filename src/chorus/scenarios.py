"""Scenario YAML schema, loader and the binding between a scenario and a running chat (spec 10).

A scenario scripts one or more chats. The same file drives the simulator, mock and live
server runs and the router evals. `ScenarioBinding` is what a player (the simulator's
runner, or a real-clock ScenarioPlayer) needs to connect scenario message ids to the seqs
of a running chat: the OracleClassifier and the MockBrain both read it.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from chorus.agents.mock_brain import DEFAULT_REFOLD_STEPS, DEFAULT_STEPS
from chorus.config import Settings
from chorus.events import ClassKind
from chorus.sim.assertions import Assertion

SCENARIO_DIR = Path(os.environ.get("CHORUS_SCENARIOS", Path(__file__).resolve().parents[2] / "scenarios"))
DEFAULT_CHAT_ID = "main"


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Expect(_M):
    kind: ClassKind
    target: str | None = None  # id of the message that created the target request
    confidence: float = 1.0


class LiveAfter(_M):
    event: str
    request: str
    nth: int = 1
    delay: float = 0.0
    tool: str | None = None


class ScenarioMessage(_M):
    id: str
    at: float
    sender: str = Field(alias="from")
    text: str
    reply_to: str | None = None  # a message id
    expect: Expect | None = None
    live_after: LiveAfter | None = None


class Kill(_M):
    at: float
    request: str  # kills the live agent of this request's thread
    live_after: LiveAfter | None = None


class WorkScript(_M):
    steps: list[float] = Field(default_factory=lambda: list(DEFAULT_STEPS))
    refold_steps: list[float] = Field(default_factory=lambda: list(DEFAULT_REFOLD_STEPS))


class MockSpec(_M):
    router_latency: float = 0.0
    router_latency_by_message: dict[str, float] = Field(default_factory=dict)
    work: dict[str, WorkScript] = Field(default_factory=dict)
    # What the oracle says instead of `expect`, to script a classifier mistake in mock runs.
    oracle_overrides: dict[str, Expect] = Field(default_factory=dict)


class LiveSpec(_M):
    router: Literal["live", "oracle"] = "live"
    overrides: dict[str, Any] = Field(default_factory=dict)


class ChatSpec(_M):
    id: str
    messages: list[ScenarioMessage]
    kills: list[Kill] = Field(default_factory=list)


class Scenario(_M):
    name: str
    description: str = ""
    people: list[str] = Field(default_factory=list)
    overrides: dict[str, Any] = Field(default_factory=dict)
    live: LiveSpec = Field(default_factory=LiveSpec)
    messages: list[ScenarioMessage] = Field(default_factory=list)
    kills: list[Kill] = Field(default_factory=list)
    chats: list[ChatSpec] = Field(default_factory=list)
    expect_failures: list[str] = Field(default_factory=list)
    mock: MockSpec = Field(default_factory=MockSpec)
    assertions: list[Assertion] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> Scenario:
        if self.chats and (self.messages or self.kills):
            raise ValueError("use either top-level messages/kills or chats, not both")
        if not self.chats and not self.messages:
            raise ValueError("a scenario needs messages")
        known = set(Settings.model_fields)
        for k in list(self.overrides) + list(self.live.overrides):
            if k not in known:
                raise ValueError(f"unknown setting in overrides: {k}")
        ids: list[str] = []
        for chat in self.chat_specs():
            if ":" in chat.id:
                raise ValueError("a chat id must not contain ':'")
            local: list[str] = []
            for m in chat.messages:
                if m.id in ids:
                    raise ValueError(f"duplicate message id {m.id}")
                if m.reply_to is not None and m.reply_to not in local:
                    raise ValueError(f"{m.id}: reply_to {m.reply_to} is not an earlier message in the chat")
                for exp in (m.expect, self.mock.oracle_overrides.get(m.id)):
                    if exp is not None and exp.target is not None and exp.target not in local:
                        raise ValueError(f"{m.id}: target {exp.target} is not an earlier message in the chat")
                ids.append(m.id)
                local.append(m.id)
            for kill in chat.kills:
                if kill.request not in local:
                    raise ValueError(f"kill names unknown message {kill.request}")
        refs = list(self.expect_failures) + list(self.mock.work) + list(self.mock.router_latency_by_message)
        refs += list(self.mock.oracle_overrides)
        for a in self.assertions:
            refs += a.refs()
        for ref in refs:
            if ref not in ids:
                raise ValueError(f"unknown message id {ref}")
        return self

    # ---- views ----

    def chat_specs(self) -> list[ChatSpec]:
        if self.chats:
            return list(self.chats)
        return [ChatSpec(id=DEFAULT_CHAT_ID, messages=self.messages, kills=self.kills)]

    def all_messages(self) -> list[ScenarioMessage]:
        return [m for c in self.chat_specs() for m in c.messages]

    def script(self, mid: str) -> WorkScript:
        return self.mock.work.get(mid) or WorkScript()

    @property
    def duration_s(self) -> float:
        """The last scripted message or kill time."""
        times = [m.at for m in self.all_messages()] + [k.at for c in self.chat_specs() for k in c.kills]
        return max(times) if times else 0.0

    @property
    def live_ok(self) -> bool:
        """Whether the scenario makes sense with real agents (no scripted failures or kills)."""
        return not self.expect_failures

    def scripted_work_s(self) -> float:
        total = 0.0
        for m in self.all_messages():
            s = self.script(m.id)
            total += sum(s.steps) + sum(s.refold_steps)
        return total

    def time_cap(self) -> float:
        """Simulator time cap (spec 8.1)."""
        return self.duration_s + self.scripted_work_s() + 60.0

    def to_yaml(self) -> str:
        data = self.model_dump(by_alias=True, exclude_defaults=True, mode="json")
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=1000)


class ScenarioBinding:
    """Connects one scenario chat to one running chat: message id <-> seq.

    The player calls `bind(seq, message_id)` right after posting each scenario message
    (post_message is synchronous, so the router cannot see the message first)."""

    def __init__(self, scenario: Scenario, chat: ChatSpec | None = None, chat_id: str | None = None) -> None:
        self.scenario = scenario
        self.chat = chat or scenario.chat_specs()[0]
        self.chat_id = chat_id or self.chat.id
        self.by_id: dict[str, ScenarioMessage] = {m.id: m for m in self.chat.messages}
        self._seq: dict[str, int] = {}
        self._mid: dict[int, str] = {}

    def has(self, mid: str) -> bool:
        return mid in self.by_id

    def bind(self, seq: int, mid: str) -> None:
        self._seq[mid] = seq
        self._mid[seq] = mid

    def bind_from_messages(self, messages: list[Any]) -> None:
        """Rebuild the binding from a chat's messages (a trace, or recovered state): each
        inbound message, in seq order, is the earliest unbound scenario message with the
        same sender and text. A message left over after that (a trace recorded before the
        scenario's wording changed) is the earliest still unbound scenario message from the
        same sender."""
        unbound = [m for m in sorted(self.chat.messages, key=lambda m: m.at) if m.id not in self._seq]
        for exact in (True, False):
            for msg in sorted(messages, key=lambda m: m.seq):
                if msg.is_agent or msg.seq in self._mid:
                    continue
                for sm in unbound:
                    if sm.sender == msg.sender and (sm.text == msg.text or not exact):
                        self.bind(msg.seq, sm.id)
                        unbound.remove(sm)
                        break

    def seq_of(self, mid: str) -> int | None:
        return self._seq.get(mid)

    def mid_of(self, seq: int) -> str | None:
        return self._mid.get(seq)

    def request_id(self, mid: str) -> str | None:
        seq = self._seq.get(mid)
        return f"{self.chat_id}:{seq}" if seq is not None else None

    def mid_of_request(self, request_id: str) -> str | None:
        return self._mid.get(int(request_id.rsplit(":", 1)[1]))

    def unbound(self) -> list[ScenarioMessage]:
        return [m for m in self.chat.messages if m.id not in self._seq]

    # ---- what the OracleClassifier reads ----

    def label_for(self, seq: int) -> tuple[str, str | None, float] | None:
        """(kind, target request id, confidence) for a scenario message, else None."""
        mid = self._mid.get(seq)
        if mid is None:
            return None
        exp = self.scenario.mock.oracle_overrides.get(mid) or self.by_id[mid].expect
        if exp is None:
            return None
        target = self.request_id(exp.target) if exp.target is not None else None
        return (exp.kind, target, exp.confidence)

    def latency_for(self, seq: int) -> float:
        mid = self._mid.get(seq)
        mock = self.scenario.mock
        if mid is not None and mid in mock.router_latency_by_message:
            return mock.router_latency_by_message[mid]
        return mock.router_latency

    # ---- what the MockBrain reads ----

    def script_for(self, request_id: str) -> WorkScript:
        mid = self.mid_of_request(request_id)
        return self.scenario.script(mid) if mid is not None else WorkScript()

    def expected_failures(self) -> list[str]:
        out = []
        for mid in self.scenario.expect_failures:
            rid = self.request_id(mid) if mid in self.by_id else None
            if rid is not None:
                out.append(rid)
        return out


def parse_scenario(data: dict[str, Any] | str) -> Scenario:
    if isinstance(data, str):
        data = yaml.safe_load(data)
    return Scenario.model_validate(data)


def scenario_path(name: str, directory: Path | None = None) -> Path:
    p = Path(name)
    if p.suffix in (".yaml", ".yml") and p.exists():
        return p
    return (directory or SCENARIO_DIR) / f"{name}.yaml"


def load_scenario(name: str, directory: Path | None = None) -> Scenario:
    """Load by name (from scenarios/) or by path."""
    path = scenario_path(name, directory)
    with open(path, encoding="utf-8") as f:
        return parse_scenario(yaml.safe_load(f))


def list_scenarios(directory: Path | None = None) -> list[str]:
    d = directory or SCENARIO_DIR
    return sorted(p.stem for p in d.glob("*.yaml"))


def load_all(directory: Path | None = None) -> list[Scenario]:
    return [load_scenario(n, directory) for n in list_scenarios(directory)]


def __getattr__(name: str) -> Any:
    """`chorus.scenarios.ScenarioPlayer` (spec 7) lives in chorus.player, which imports the
    engine; it is resolved lazily so this module stays importable by the engine's parts."""
    if name in ("ScenarioPlayer", "LiveKit"):
        from chorus import player

        return getattr(player, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
