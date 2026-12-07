"""MockBrain: scripted and deterministic (spec 6.4)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from chorus.agents.brain import Action, Conversation, Submit, ToolCall, ToolCalls
from chorus.state import ChatState

DEFAULT_STEPS = [2.0]
DEFAULT_REFOLD_STEPS = [1.0]


@dataclass
class Script:
    steps: list[float] = field(default_factory=lambda: list(DEFAULT_STEPS))
    refold_steps: list[float] = field(default_factory=lambda: list(DEFAULT_REFOLD_STEPS))


@dataclass
class _State:
    remaining: list[float]
    seen: int


def canonical(state: ChatState, request_id: str, stamp: int) -> str:
    """`<label>@<stamp>: ` then the texts of the request's board turns with seq <= stamp,
    joined with '|'. Computed from the board, never from the conversation."""
    r = state.requests[request_id]
    return f"{r.label}@{stamp}: " + "|".join(t.text for t in r.turns if t.seq <= stamp)


class MockBrain:
    def __init__(
        self,
        state: ChatState,
        script_for: Callable[[str], Any] | None = None,
        speed: float = 1.0,
        name: str = "mock",
    ) -> None:
        self.board_state = state
        self.script_for = script_for or (lambda request_id: Script())
        self.speed = speed
        self.name = name
        self.state: dict[str, _State] = {}
        self._n = 0

    def _new_id(self) -> str:
        self._n += 1
        return f"{self.name}_{self._n}"

    async def next_action(self, convo: Conversation) -> Action:
        rid = convo.current_request_id
        assert rid is not None and convo.current_label is not None
        script = self.script_for(rid)
        if rid not in self.state:  # first sight of this request by this brain
            answered = convo.was_answered.get(rid, False)
            self.state[rid] = _State(remaining=[] if answered else list(script.steps), seen=0 if answered else 1)
        s = self.state[rid]
        while s.seen < convo.fold_count.get(rid, 0):  # each later fold adds the refold steps once
            s.remaining += list(script.refold_steps)
            s.seen += 1
        if s.remaining:
            seconds = s.remaining.pop(0) / self.speed
            return ToolCalls([ToolCall(self._new_id(), "noop", {"seconds": seconds})])
        return Submit(convo.current_label, canonical(self.board_state, rid, convo.stamp), tool_use_id=None)
