"""LLMClassifier (spec 6.1): one small Claude call per message the rules do not settle.

Verified against the current API (see NOTES-live.md): the router model accepts a forced
`tool_choice`, which also skips thinking; sampling parameters are no longer accepted, so
variance is held down with the forced call, a strict enum schema, thinking off and low effort.

Anything other than one well-formed `classify` call raises ClassifierError. The router turns
any exception into the non-destructive default.
"""
from __future__ import annotations

import re
from typing import Any

from chorus.router.classifier import Decision, Kind
from chorus.router.prompts import (
    BATCH_SYSTEM_PROMPT,
    CLASSIFY_BATCH_TOOL,
    CLASSIFY_TOOL,
    SYSTEM_PROMPT,
    render_batch_user_content,
    render_user_content,
)
from chorus.state import Message, Request

MAX_TOKENS = 300
TARGETED = (Kind.AMEND, Kind.FOLLOW_UP, Kind.CANCEL)


class ClassifierError(RuntimeError):
    """The model's reply could not be used as a decision."""


def _get(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


class LLMClassifier:
    def __init__(
        self,
        client: Any,
        model: str,
        *,
        timeout_s: float | None = None,
        max_tokens: int = MAX_TOKENS,
        effort: str | None = "low",
        system_prompt: str = SYSTEM_PROMPT,
    ) -> None:
        # SDK max_retries 1 (spec 6.1). A stub client without with_options is used as it is.
        with_options = getattr(client, "with_options", None)
        opts: dict[str, Any] = {"max_retries": 1}
        if timeout_s is not None:
            opts["timeout"] = timeout_s
        self.client = with_options(**opts) if callable(with_options) else client
        self.model = model
        self.max_tokens = max_tokens
        self.effort = effort
        self.system_prompt = system_prompt
        self.last_usage: Any = None
        #: Optional: the text of the answer last posted for a request, shown with the candidate.
        self.answer_for: Any = None

    def request_params(self, msg: Message, cands: list[Request], recent: list[Message]) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            # The system prompt and tool are identical on every call, so they are cached.
            "system": [{"type": "text", "text": self.system_prompt, "cache_control": {"type": "ephemeral"}}],
            "tools": [CLASSIFY_TOOL],
            "tool_choice": {"type": "tool", "name": CLASSIFY_TOOL["name"], "disable_parallel_tool_use": True},
            "thinking": {"type": "disabled"},
            "messages": [{"role": "user", "content": render_user_content(msg, cands, recent, self._answers(cands))}],
        }
        if self.effort:
            params["output_config"] = {"effort": self.effort}
        return params

    def _answers(self, cands: list[Request]) -> dict[str, str]:
        if self.answer_for is None:
            return {}
        out: dict[str, str] = {}
        for c in cands:
            text = self.answer_for(c)
            if text:
                out[c.id] = text
        return out

    async def classify(self, msg: Message, cands: list[Request], recent: list[Message]) -> Decision:
        response = await self.client.messages.create(**self.request_params(msg, cands, recent))
        self.last_usage = _get(response, "usage")
        return parse_decision(response, cands)


    # ---- several waiting messages in one call ----

    def batch_request_params(self, msgs: list[Message], cands: list[Request], recent: list[Message]) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 200 + 60 * len(msgs),
            "system": [{"type": "text", "text": BATCH_SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
            "tools": [CLASSIFY_BATCH_TOOL],
            "tool_choice": {"type": "tool", "name": CLASSIFY_BATCH_TOOL["name"], "disable_parallel_tool_use": True},
            "thinking": {"type": "disabled"},
            "messages": [{"role": "user", "content": render_batch_user_content(msgs, cands, recent, self._answers(cands))}],
        }
        if self.effort:
            params["output_config"] = {"effort": self.effort}
        return params

    async def classify_batch(self, msgs: list[Message], cands: list[Request], recent: list[Message]) -> list[Decision]:
        """One Decision per message, in order. A target may be the id of the request an earlier
        message in the batch will create (chat_id:seq). Raises ClassifierError on anything else
        than one well-formed entry per message; the router then classifies them one at a time."""
        response = await self.client.messages.create(**self.batch_request_params(msgs, cands, recent))
        self.last_usage = _get(response, "usage")
        return parse_batch(response, msgs, cands)


_MESSAGE_REF_RE = re.compile(r"^(?:message|msg|m)\s*#?\s*(\d+)$", re.IGNORECASE)


def parse_batch(response: Any, msgs: list[Message], cands: list[Request]) -> list[Decision]:
    stop = _get(response, "stop_reason")
    if stop == "max_tokens":
        raise ClassifierError("the classify_batch call was cut off at the token limit")
    calls = [
        b
        for b in (_get(response, "content") or [])
        if _get(b, "type") == "tool_use" and _get(b, "name") == CLASSIFY_BATCH_TOOL["name"]
    ]
    if not calls:
        raise ClassifierError(f"no classify_batch tool call (stop_reason={stop})")
    data = _get(calls[0], "input")
    rows = data.get("decisions") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ClassifierError("classify_batch input has no list of decisions")
    if [r.get("seq") for r in rows] != [m.seq for m in msgs]:
        raise ClassifierError("classify_batch did not return exactly one entry per message, in order")
    by_label = {c.label.upper(): c.id for c in cands}
    out: list[Decision] = []
    creates: set[int] = set()  # earlier messages in the batch labelled as creating a request
    for msg, row in zip(msgs, rows):
        try:
            kind = Kind(str(row.get("kind", "")).strip().upper())
        except ValueError:
            raise ClassifierError(f"unknown kind {row.get('kind')!r}") from None
        confidence = row.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0.0 <= confidence <= 1.0:
            raise ClassifierError(f"confidence is not a number from 0 to 1: {confidence!r}")
        label = row.get("target")
        if label is not None and not isinstance(label, str):
            raise ClassifierError(f"target is not a label or null: {label!r}")
        if isinstance(label, str) and label.strip().lower() in ("", "null", "none"):
            label = None
        target: str | None = None
        if kind in TARGETED:
            if label is None:
                raise ClassifierError(f"{kind.value} without a target")
            ref = _MESSAGE_REF_RE.match(label.strip())
            if ref is not None and int(ref.group(1)) in creates:
                target = f"{msg.chat_id}:{int(ref.group(1))}"  # the id that message's request will have
            else:
                target = by_label.get(label.strip().upper())
            if target is None:
                raise ClassifierError(f"unknown target {label!r}")
        if kind in (Kind.NEW, Kind.FOLLOW_UP):
            creates.add(msg.seq)
        out.append(Decision(kind=kind, target=target, confidence=float(confidence), reason="", method="model"))
    return out


def parse_decision(response: Any, cands: list[Request]) -> Decision:
    """Map the model's classify call to a Decision, resolving the label to a request id."""
    stop = _get(response, "stop_reason")
    calls = [
        b
        for b in (_get(response, "content") or [])
        if _get(b, "type") == "tool_use" and _get(b, "name") == CLASSIFY_TOOL["name"]
    ]
    if stop == "max_tokens":
        raise ClassifierError("the classify call was cut off at the token limit")
    if not calls:
        raise ClassifierError(f"no classify tool call (stop_reason={stop})")
    data = _get(calls[0], "input")
    if not isinstance(data, dict):
        raise ClassifierError("classify input is not an object")

    try:
        kind = Kind(str(data.get("kind", "")).strip().upper())
    except ValueError:
        raise ClassifierError(f"unknown kind {data.get('kind')!r}") from None

    confidence = data.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0.0 <= confidence <= 1.0:
        raise ClassifierError(f"confidence is not a number from 0 to 1: {confidence!r}")

    reason = data.get("reason")  # no longer asked for: a written reason was most of the output time
    if not isinstance(reason, str):
        reason = ""

    label = data.get("target")
    if label is not None and not isinstance(label, str):
        raise ClassifierError(f"target is not a label or null: {label!r}")
    if isinstance(label, str) and label.strip().lower() in ("", "null", "none"):
        label = None

    target: str | None = None
    if kind in TARGETED:
        if label is None:
            raise ClassifierError(f"{kind.value} without a target")
        by_label = {c.label.upper(): c.id for c in cands}
        target = by_label.get(label.strip().upper())
        if target is None:
            raise ClassifierError(f"unknown request label {label!r}")
    return Decision(kind=kind, target=target, confidence=float(confidence), reason=reason.strip(), method="model")
