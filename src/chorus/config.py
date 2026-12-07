"""Settings (spec 5.7). Field names are the environment variable names, so a
per-chat override is just `settings.model_copy(update={...})`."""
from __future__ import annotations

from typing import Any

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=True)

    ANTHROPIC_API_KEY: str | None = None
    MASSIVE_API_KEY: str | None = None
    ROUTER_MODEL: str = "claude-haiku-5-5"
    AGENT_MODEL: str = "claude-sonnet-5-5"
    COWORKER_MODEL: str = "claude-haiku-5-5"
    ROUTER_TIMEOUT_S: float = 8
    ROUTER_MIN_CONFIDENCE: float = 0.6
    AMEND_WINDOW_S: float = 45
    CANDIDATE_WINDOW_S: float = 600
    KEEP_ALIVE_S: float = 120
    AGENT_CONTEXT_TOKEN_LIMIT: int = 60000
    MAX_STEPS: int = 12
    REQUEST_DEADLINE_S: float = 3600
    #: Stop a step's running tools the moment its request is amended or ends.
    #: On for live chats; off by default so simulator and mock runs keep the spec's step-boundary timing.
    PREEMPT_TOOLS: bool = False
    #: Live chats: classify up to this many waiting messages ahead of their turn (0 = strictly one at a time).
    ROUTER_PREFETCH: int = 0
    AGENT_RESTARTS: int = 2
    MAX_ACTIVE_THREADS_PER_CHAT: int = 8
    MAX_CONCURRENT_LLM: int = 4
    SUBMIT_DELAY_S: float = 0
    TOOL_LATENCY_SCALE: float = 1.0
    DB_PATH: str = "data/chorus.db"

    def with_overrides(self, overrides: dict[str, Any] | None) -> Settings:
        if not overrides:
            return self
        unknown = [k for k in overrides if k not in type(self).model_fields]
        if unknown:
            raise ValueError(f"unknown settings: {unknown}")
        return type(self).model_validate({**self.model_dump(), **overrides})

    def public(self) -> dict[str, Any]:
        """Everything except the keys; safe to log, emit and return from the API."""
        return self.model_dump(exclude={"ANTHROPIC_API_KEY", "MASSIVE_API_KEY"})


def load_settings() -> Settings:
    return Settings()


def sim_settings(overrides: dict[str, Any] | None = None) -> Settings:
    """Defaults only: ignores .env and the environment, so simulator runs are reproducible."""
    return Settings.model_construct(**{k: f.default for k, f in Settings.model_fields.items()}).with_overrides(
        overrides
    )
