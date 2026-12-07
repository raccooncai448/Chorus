"""Request and response bodies of the HTTP API (spec 7)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Mode = Literal["mock", "live"]
Activity = Literal["off", "low", "high"]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConfigOut(BaseModel):
    live_available: bool
    live_detail: str
    router_model: str
    agent_model: str
    coworkers_available: bool
    coworker_model: str
    market_data: Literal["massive", "none"] = "none"  # where agent-written tools get data
    market_data_detail: str = ""
    sandbox: Literal["seatbelt", "subprocess"] = "subprocess"  # how agent-written tools are confined
    defaults: dict[str, Any]


class CreateChatIn(_Body):
    mode: Mode = "mock"
    overrides: dict[str, Any] | None = None
    coworkers: Activity = "off"


class CoworkersIn(_Body):
    activity: Activity


class CoworkersOut(BaseModel):
    activity: Activity
    names: list[str]
    available: bool


class ChatOut(BaseModel):
    chat_id: str


class MessageIn(_Body):
    sender: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=4000)
    reply_to: int | None = None
    broadcast: bool = False  # also show a thread reply in the channel; ignored without reply_to


class MessageOut(BaseModel):
    seq: int
    eid: int


class EventsOut(BaseModel):
    events: list[dict[str, Any]]


class ScenarioOut(BaseModel):
    name: str
    description: str
    people: list[str]
    duration_s: float
    live_ok: bool


class RunIn(_Body):
    mode: Mode = "mock"
    speed: float | None = Field(default=None, gt=0, le=64)
    serial: bool = False


class TraceInfo(BaseModel):
    name: str
    scenario: str
    tag: str
    events: int
    duration_s: float


class TraceOut(BaseModel):
    name: str
    scenario: str
    tag: str
    events: list[dict[str, Any]]
