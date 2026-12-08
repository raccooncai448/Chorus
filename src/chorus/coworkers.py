"""Simulated co-workers: Alice, Bob, Carol and Dave, played by one serial model loop per chat.

    sim = CoworkerSim(rt, client, settings.COWORKER_MODEL)
    sim.set_activity("high")        # 'off' | 'low' | 'high'; starts or stops the task
    await sim.stop()

One asyncio task makes one model call at a time. Each call sees the transcript and returns, through
a forced tool call, either "pass" or one message, which is posted with engine.post_message: a
co-worker's message goes through the router like any person's.

When the loop calls the model:
- a message that @mentions a persona, or replies to one of that persona's messages, queues a call
  in which only that persona may speak (the only trigger at level 'low');
- at 'high', a message from a person or from the agent also queues an open call (anyone, or nobody),
  and an idle timer (2 to 5 s on High) does the same.
At most BUDGET co-worker messages are posted after the last message from a real person.

"Is typing": the sim broadcasts transient WebSocket frames {"type": "typing", "sender": name,
"on": true|false}. A persona a real person addressed is shown typing from the moment the message
is picked up (before the delay and the model call) until their message is posted, or until it is
settled that they will not speak. In an open or idle call the speaker is known only when the model
returns, so on:true goes out then, TYPING_S before the message.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import re
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from chorus.ingest import ASSISTANT_NAME, BadMessage, mentions_assistant
from chorus.state import ChatState, Message

if TYPE_CHECKING:  # pragma: no cover
    from chorus.engine import ChatRuntime

log = logging.getLogger("chorus.coworkers")

PERSONAS: dict[str, str] = {
    "Alice": "perps trader; runs the BTC and ETH book, watches price action and volatility, decisive and a bit impatient",
    "Bob": "risk manager; cares about drawdowns, volatility and how correlated the positions are, dry and sceptical",
    "Carol": "research analyst; writes the desk's daily note, likes week-over-week comparisons, curious and precise",
    "Dave": "trading ops; handles settlements, exchange transfers and the hedging tickets (SOL, AVAX, DOGE), laid back",
}
NAMES: tuple[str, ...] = tuple(PERSONAS)
LEVELS: tuple[str, ...] = ("off", "low", "high")
HUMAN = "User"

BUDGET = 40  # co-worker messages since the last message from a real person
TRANSCRIPT_LIMIT = 150
TEXT_CHARS = 500
MAX_TEXT = 600
MAX_TOKENS = 300
CALL_TIMEOUT_S = 30.0
REPLY_DELAY_S = (1.5, 4.0)
IDLE_S = {"high": (2.0, 5.0)}
TYPING_S = 1.0
BACKOFF_MAX_S = 60.0
MAX_ATTEMPTS = 3

MENTION_RE = re.compile(r"@(" + "|".join(NAMES) + r")\b", re.IGNORECASE)
# A real person addressing a co-worker by name without the @: the name is the first word, or
# follows a short opener, and is followed by a space, comma or colon ("Alice please work on this",
# "alice, can you...", "hey Bob ..."). Deliberately narrow: "Bob's numbers" and "ask Alice" do not count.
LEADING_NAME_RE = re.compile(
    r"^\s*(?:(?:hey|hi|yo|ok|thanks)[\s,]+)?(" + "|".join(NAMES) + r")(?=[\s,:])", re.IGNORECASE
)

# A co-worker announcing work for the assistant instead of doing it ("will ask chorus for vol").
PROMISE_RE = re.compile(
    r"\b(?:i'?ll|i will|will|gonna|going to|let me|lemme|about to)\b[^.?!]{0,60}\bchorus\b"
    r"|\b(?:ask|asking|ping|pinging|check with|work with|get)\s+chorus\b",
    re.IGNORECASE,
)

LEVEL_NOTES = {
    "low": (
        "The desk is heads-down. People hardly talk: someone writes only when a message @mentions "
        "them by name or replies directly to one of their messages, and then only that person answers, "
        "in one short line. No idle chatter, no new topics, and no asks of their own unless a person has just "
        "given them something to do (see Assigned work)."
    ),
    "high": (
        "A very busy desk channel. Everyone is driving their own piece of work forward and nobody waits to be "
        "asked: each person proactively starts new lines of work, brings up fresh angles and assets, and "
        "takes them to @Chorus straight away. They ask "
        "@Chorus for the market data their work needs, react to the answers, sometimes change an ask "
        'right after making it ("actually make it 30 days", "add ETH too"), ask a follow-up, and talk to '
        "each other and to @User. Almost every turn somebody speaks: pass only when a co-worker message was "
        "posted in the last couple of seconds. Not the same person every time, and not the same topic for long: "
        "different people run different threads of work in parallel, and several asks to @Chorus are often open at once."
    ),
}

SYSTEM_PROMPT = (
    """\
You write the messages of four co-workers in the group chat of a crypto trading desk. The chat has \
one real person, whose name is User, and an AI assistant named Chorus that looks up market data \
(prices, price history, returns, volatility and comparisons for crypto such as BTC, ETH and SOL and for \
US stocks and ETFs such as NVDA, AAPL and SPY, plus stock news; it has no funding rates, open interest \
or order-book data, and its crypto prices are end-of-day) and answers requests \
in the chat. It is addressed as @Chorus (@agent is an accepted alias for it, but the co-workers \
write @Chorus). You never write as User and never as Chorus.

# The co-workers

"""
    + "\n".join(f"- {name}: {role}." for name, role in PERSONAS.items())
    + """

Keep each one in character and consistent with what they said earlier in the transcript.

# Each turn

You get the transcript so far, the desk's current activity level, and who may speak now. You call \
the speak tool exactly once: either action "pass" (nobody writes anything) or action "speak" with \
ONE message from ONE co-worker. Choosing "pass" is normal and often right: real people do not \
answer everything. When the turn says a co-worker must answer, they answer.

# Activity levels

- low: """
    + LEVEL_NOTES["low"]
    + """
- high: """
    + LEVEL_NOTES["high"]
    + """

# Assigned work

When a person asks a co-worker to do something ("@Alice can you analyze this further, work with \
Chorus", "Bob please look into NVDA", "go ahead"), the co-worker DOES it in that very message, at \
every activity level. They never just announce it ("on it", "will ask chorus", "going ahead now") \
and stop: nothing else will prompt them, so an announcement means the work never happens. If the \
work needs market data or analysis, their message IS the concrete request to the assistant, written \
with @Chorus and specific enough to act on ("@Chorus for MSFT and GOOGL over the last 90 days, give \
me annualised vol and max drawdown and say which is riskier"), posted as a reply in the same thread \
so Chorus has the context. A two-word lead-in is fine ("on it. @Chorus ..."). When Chorus then \
answers that request, the co-worker reads the answer and reports back to the person who assigned \
the work in one or two short lines with their own take (addressing them with @Name), or asks \
@Chorus one further question if the answer is not enough yet; after reporting back they are done.

# How they write

- Short and Slack-like: one line, usually under 20 words, one thought or one ask per message. \
Casual, mostly lowercase, light punctuation. No markdown, no lists, no headings, no emoji spam (an \
emoji is rare), no sign-offs, no explaining why they want something.
- Spread the talk around: when the last co-worker messages all came from one person, the next one \
comes from somebody else with their own concern, unless that person was addressed.
- To ask the assistant for something, write @Chorus in the message ("@Chorus how has SOL done over \
the last week?"). To address a person, write @Name: @Alice, @Bob, @Carol, @Dave or @User.
- Never answer a market-data question yourself. Prices, returns and every other market figure come from \
@Chorus: a co-worker who wants a number asks @Chorus, and nobody quotes a figure that is not already \
in the transcript. If User asks the room for data, leave it to Chorus.
- A co-worker can have opinions, plans, worries and jokes, can react to an answer from Chorus \
("thanks, higher than i thought"), and can correct or extend their own ask while Chorus is \
working on it.
- Do not repeat what was just said, do not have a co-worker answer their own question, and do not \
pile on: if two co-workers have just reacted to something, a third stays out.
- Set reply_to to the seq of the message being answered when the message is a direct reply to it \
(an amendment to your own ask replies to that ask; a reaction to an answer from Chorus replies to the \
answer); otherwise null. A message with reply_to is a thread reply: like in Slack it is shown only \
inside that thread, not in the channel. In the transcript "(reply to N)" marks a thread reply.
- Set broadcast to true to also show a thread reply in the channel. Use it rarely, only when the \
reply matters to the whole channel; normally false, and always false when reply_to is null.
- When action is "pass", set sender to any allowed name, text to "", reply_to to null and \
broadcast to false."""
)


@dataclass
class Plan:
    """One model call: who may speak and why."""

    kind: str  # 'addressed' | 'open' | 'idle'
    speakers: tuple[str, ...]
    must_speak: bool = False
    trigger_seq: int | None = None
    attempts: int = 0
    follow_through: bool = False  # the speaker promised to ask Chorus and has not: make them do it

    @property
    def announced(self) -> bool:
        """The speaker is known and must speak, so they show as typing while the plan is pending."""
        return self.kind == "addressed" and self.must_speak


@dataclass(frozen=True)
class Line:
    """The model's decision when somebody speaks."""

    sender: str
    text: str
    reply_to: int | None = None
    broadcast: bool = False


def _get(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def is_coworker(sender: str) -> bool:
    return sender in NAMES


def is_person(m: Message) -> bool:
    """A real person: not the agent and not one of the simulated co-workers."""
    return not m.is_agent and m.sender not in NAMES


def mentioned_names(text: str) -> list[str]:
    """The personas @mentioned in a text, in order, each once: '@bob and @Carol' -> ['Bob', 'Carol']."""
    by_lower = {n.lower(): n for n in NAMES}
    out: list[str] = []
    for m in MENTION_RE.finditer(text):
        name = by_lower[m.group(1).lower()]
        if name not in out:
            out.append(name)
    return out


def leading_name(text: str) -> str | None:
    """The persona a text starts by addressing without an @: 'hey bob, lunch?' -> 'Bob'."""
    m = LEADING_NAME_RE.match(text)
    return {n.lower(): n for n in NAMES}[m.group(1).lower()] if m else None


def addressed_names(msg: Message, state: ChatState) -> list[str]:
    """The co-workers a message is addressed to: @mentions, then (from a real person only) a name
    the message starts with, then the author of the message it replies to. The sender is never
    addressed by their own message."""
    out = [] if msg.is_agent else mentioned_names(msg.text)
    if is_person(msg):
        lead = leading_name(msg.text)
        if lead is not None and lead not in out:
            out.append(lead)
    if msg.reply_to is not None:
        parent = state.messages.get(msg.reply_to)
        if parent is not None and not parent.is_agent and is_coworker(parent.sender) and parent.sender not in out:
            out.append(parent.sender)
    return [n for n in out if msg.is_agent or n != msg.sender]


def plans_for(msg: Message, state: ChatState, level: str) -> list[Plan]:
    """The calls a new message causes at a level. At 'low' only addressed co-workers are asked."""
    if level not in ("low", "high"):
        return []
    person = is_person(msg)
    plans = [Plan("addressed", (name,), must_speak=person, trigger_seq=msg.seq) for name in addressed_names(msg, state)]
    if level == "high" and not plans and (person or msg.is_agent):
        plans.append(Plan("open", NAMES, trigger_seq=msg.seq))
    return plans


def messages_since_person(state: ChatState) -> int:
    """Co-worker messages after the last message from a real person."""
    n = 0
    for seq in sorted(state.messages, reverse=True):
        m = state.messages[seq]
        if is_person(m):
            break
        if not m.is_agent:
            n += 1
    return n


def speak_tool(plan: Plan) -> dict[str, Any]:
    return {
        "name": "speak",
        "description": "Record what happens in the chat next: one co-worker's message, or nothing.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["speak"] if plan.must_speak else ["speak", "pass"]},
                "sender": {"type": "string", "enum": list(plan.speakers)},
                "text": {"type": "string", "description": "The chat message; empty when action is pass"},
                "reply_to": {"type": ["integer", "null"], "description": "seq of the message replied to, or null"},
                "broadcast": {
                    "type": "boolean",
                    "description": "also show a thread reply in the channel; rarely true, false without reply_to",
                },
            },
            "required": ["action", "sender", "text", "reply_to", "broadcast"],
            "additionalProperties": False,
        },
    }


def _clip(text: str, limit: int) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def render_transcript(state: ChatState, limit: int = TRANSCRIPT_LIMIT) -> str:
    lines = []
    for seq in sorted(state.messages)[-limit:]:
        m = state.messages[seq]
        who = ASSISTANT_NAME if m.is_agent else m.sender
        reply = ""
        if m.reply_to is not None:
            reply = f" (reply to {m.reply_to}{', also sent to the channel' if m.broadcast else ''})"
        lines.append(f"[{m.seq}] {who}{reply}: {_clip(m.text, TEXT_CHARS)}")
    return "\n".join(lines) if lines else "(the chat is empty)"


def render_turn(state: ChatState, plan: Plan, level: str, now: float) -> str:
    parts = [f"<transcript>\n{render_transcript(state)}\n</transcript>"]
    facts = [f"Activity level: {level}. {LEVEL_NOTES[level]}"]
    if state.messages:
        last = state.messages[max(state.messages)]
        facts.append(f"The last message was written {max(0, round(now - last.t))} s ago.")
    used = messages_since_person(state)
    if used >= BUDGET // 2:
        facts.append("The co-workers have been talking for a while without User; let the conversation wind down.")
    if plan.kind == "addressed":
        name = plan.speakers[0]
        what = f"Message {plan.trigger_seq} is addressed to {name}. Only {name} may speak now."
        if plan.follow_through:
            what = (
                f"In message {plan.trigger_seq} {name} said they would take something to Chorus but did not "
                f"actually ask. Only {name} may speak now, and {name} must now write the concrete request "
                f"itself: a message that starts with @Chorus and says exactly what to do, as a reply to "
                f"message {plan.trigger_seq} (reply_to {plan.trigger_seq})."
            )
        elif plan.must_speak:
            what += f" {name} must answer it (action speak), briefly."
        else:
            what += f" {name} answers if there is something to say; pass if the exchange is finished."
        facts.append(what)
    elif plan.kind == "open":
        facts.append(
            f"Message {plan.trigger_seq} was just posted. Any one co-worker may react to it or carry on with "
            "their own work, or nobody (pass)."
        )
    else:
        facts.append(
            "The chat has been quiet for a moment. One co-worker may start or continue something of their own "
            "(an ask to @Chorus for their work, a remark to a colleague), or nobody (pass)."
        )
    parts.append("<turn>\n" + "\n".join(facts) + "\n</turn>")
    parts.append("Call the speak tool once.")
    return "\n\n".join(parts)


def parse_line(response: Any, plan: Plan) -> Line | None:
    """The speak call as a Line, or None for a pass or anything unusable."""
    calls = [
        b for b in (_get(response, "content") or []) if _get(b, "type") == "tool_use" and _get(b, "name") == "speak"
    ]
    if not calls:
        return None
    data = _get(calls[0], "input")
    if not isinstance(data, dict) or str(data.get("action", "")).lower() != "speak":
        return None
    sender, text, reply_to = data.get("sender"), data.get("text"), data.get("reply_to")
    if sender not in plan.speakers or not isinstance(text, str) or not text.strip():
        return None
    if isinstance(reply_to, bool) or not isinstance(reply_to, int):
        reply_to = None
    broadcast = data.get("broadcast") is True and reply_to is not None
    return Line(sender, text.strip()[:MAX_TEXT], reply_to, broadcast)


class CoworkerSim:
    def __init__(
        self,
        rt: ChatRuntime,
        client: Any,
        model: str,
        *,
        rng: random.Random | None = None,
        timeout_s: float = CALL_TIMEOUT_S,
    ) -> None:
        # The SDK retries once; after that the loop backs off itself. A stub client is used as it is.
        with_options = getattr(client, "with_options", None)
        self.client = with_options(max_retries=1, timeout=timeout_s) if callable(with_options) else client
        self.rt = rt
        self.model = model
        self.rng = rng or random.Random()
        self.activity = "off"
        self.task: asyncio.Task[Any] | None = None
        self.calls = 0
        self.failures = 0  # consecutive failed calls
        self._wake = asyncio.Event()
        self._plans: deque[Plan] = deque()
        self._cursor = 0
        self._next_idle: float | None = None
        self._unsubscribe: Any = None
        self._no_follow: set[int] = set()  # seqs posted by a follow-through: never chased again
        self._typing: set[str] = set()  # personas the clients currently show as typing
        self._current: Plan | None = None  # the plan being worked on (popped from the queue)
        self._scan_due = False

    # ---- control ----

    def set_activity(self, level: str) -> None:
        """Change the level at any time. 'off' cancels the task, and with it a call in flight."""
        if level not in LEVELS:
            raise ValueError(f"unknown activity level {level!r}")
        self.activity = level
        self._next_idle = None
        if level == "off":
            self._halt()
            return
        if level == "low":
            self._plans = deque(p for p in self._plans if p.kind == "addressed")
            if self._current is not None and not self._valid(self._current):
                self._settle_typing()  # an open call in flight will post nothing
        if self.task is None or self.task.done():
            self._cursor = self.rt.state.next_seq - 1  # history is context, not a trigger
            self._plans.clear()
            self._unsubscribe = self.rt.engine.subscribe(self._on_event, self.rt.chat_id)
            self.task = asyncio.get_running_loop().create_task(self._run(), name=f"{self.rt.chat_id}/coworkers")
        self._wake.set()

    def _halt(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self.task is not None and not self.task.done():
            self.task.cancel()
        self._current = None
        self._plans.clear()
        self._settle_typing()

    async def stop(self) -> None:
        self.activity = "off"
        self._halt()
        if self.task is not None:
            await asyncio.gather(self.task, return_exceptions=True)

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def _on_event(self, e: Any) -> None:
        """Store subscriber: must stay cheap and must not emit."""
        if e.type in ("message_logged", "reply_posted"):
            self._wake.set()
            if e.type == "message_logged" and not self._scan_due:
                # Pick the message up at once, even while a model call is in flight, so an
                # addressed persona shows as typing right away. Deferred: a subscriber stays cheap.
                self._scan_due = True
                asyncio.get_running_loop().call_soon(self._scan_soon)

    def _scan_soon(self) -> None:
        self._scan_due = False
        if not self._stopped() and self.running:
            self._scan()

    # ---- "is typing" ----

    def _typing_frame(self, name: str, on: bool) -> None:
        if on:
            self._typing.add(name)
        else:
            self._typing.discard(name)
        self.rt.engine.broadcast(self.rt.chat_id, {"type": "typing", "sender": name, "on": on})

    def _pending_typists(self) -> set[str]:
        plans = [*self._plans, *([self._current] if self._current is not None else [])]
        return {p.speakers[0] for p in plans if p.announced}

    def _settle_typing(self) -> None:
        """Send on:false for everyone shown typing who has no pending plan that makes them speak."""
        keep = self._pending_typists()
        for name in sorted(self._typing - keep):
            self._typing_frame(name, False)

    # ---- the loop ----

    def _stopped(self) -> bool:
        return self.activity == "off" or self.rt.closed

    def _scan(self) -> None:
        """Turn the messages posted since the last scan into queued calls."""
        state = self.rt.state
        for seq in range(self._cursor + 1, state.next_seq):
            m = state.messages.get(seq)
            if m is None:
                continue
            for plan in plans_for(m, state, self.activity):
                if plan.kind == "open":
                    if any(p.kind == "open" for p in self._plans):
                        continue  # one open call covers a burst of messages
                elif any(p.kind == "addressed" and p.speakers == plan.speakers for p in self._plans):
                    # one answer per person per burst; the newest message is the one answered
                    self._plans = deque(
                        p for p in self._plans if not (p.kind == "addressed" and p.speakers == plan.speakers)
                    )
                self._plans.append(plan)
                if plan.announced and plan.speakers[0] not in self._typing:
                    self._typing_frame(plan.speakers[0], True)
            if (
                is_coworker(m.sender)
                and seq not in self._no_follow
                and PROMISE_RE.search(m.text)
                and not mentions_assistant(m.text)
            ):
                # Safety net: "on it, will ask chorus" with no actual ask. Make them ask, once.
                self._plans.append(Plan("addressed", (m.sender,), must_speak=True, trigger_seq=seq, follow_through=True))
                if m.sender not in self._typing:
                    self._typing_frame(m.sender, True)
        self._cursor = state.next_seq - 1

    def _idle_delay(self) -> float | None:
        span = IDLE_S.get(self.activity)
        return self.rng.uniform(*span) if span else None

    def _valid(self, plan: Plan) -> bool:
        return plan.kind == "addressed" or self.activity == "high"

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            while not self._stopped():
                self._wake.clear()
                self._scan()
                now = loop.time()
                if self._next_idle is None:
                    delay = self._idle_delay()
                    self._next_idle = now + delay if delay is not None else None
                exhausted = messages_since_person(self.rt.state) >= BUDGET
                plan: Plan | None = None
                if exhausted:
                    self._plans.clear()  # quiet until a real person speaks
                    self._settle_typing()
                elif self._plans:
                    plan = self._plans.popleft()
                elif self.activity in IDLE_S and self._next_idle is not None and now >= self._next_idle:
                    plan = Plan("idle", NAMES)
                if plan is None:
                    timeout = None
                    if not exhausted and self.activity in IDLE_S and self._next_idle is not None:
                        timeout = max(0.0, self._next_idle - now)
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._wake.wait(), timeout)
                    continue
                self._current = plan
                try:
                    if plan.kind != "idle" and plan.attempts == 0:
                        await asyncio.sleep(self.rng.uniform(*REPLY_DELAY_S))  # a person takes a moment to react
                    if self._stopped() or not self._valid(plan):
                        continue
                    await self._turn(plan)
                    self._next_idle = None
                finally:
                    # Whatever happened to the plan (posted, passed, dropped, failed for good),
                    # nobody stays shown as typing without a pending plan of their own.
                    self._current = None
                    self._settle_typing()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("co-worker sim for %s stopped on an unexpected error", self.rt.chat_id)
        finally:
            self._current = None
            self._plans.clear()
            self._settle_typing()

    async def _turn(self, plan: Plan) -> None:
        """One model call and, if somebody speaks, one posted message."""
        try:
            line = await self._call(plan)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - back off and carry on
            self.failures += 1
            backoff = min(BACKOFF_MAX_S, 2.0**self.failures)
            status = getattr(e, "status_code", None)
            log.warning(
                "co-worker call failed (%s%s); backing off %.0f s",
                type(e).__name__, f", HTTP {status}" if status is not None else "", backoff,
            )
            plan.attempts += 1
            if plan.kind == "addressed" and plan.attempts < MAX_ATTEMPTS:
                self._plans.appendleft(plan)
            self._current = None
            self._settle_typing()  # given up on: the persona stops typing before the pause, not after
            await asyncio.sleep(backoff)
            return
        self.failures = 0
        if line is None or self._stopped() or not self._valid(plan):
            return
        if not plan.announced:
            # The speaker is known only now: show them typing for a moment before the message.
            self._typing_frame(line.sender, True)
            await asyncio.sleep(TYPING_S)
        if self._stopped() or messages_since_person(self.rt.state) >= BUDGET or not self._valid(plan):
            return
        reply_to = line.reply_to if line.reply_to in self.rt.state.messages else None
        if plan.follow_through and reply_to is None:
            reply_to = plan.trigger_seq
        try:
            posted = self.rt.engine.post_message(
                self.rt.chat_id, line.sender, line.text, reply_to, line.broadcast and reply_to is not None
            )
        except (BadMessage, KeyError):  # the chat was closed under us, or the message is unusable
            log.warning("a co-worker message for %s was not accepted", self.rt.chat_id)
            return
        if plan.follow_through:
            self._no_follow.add(posted.seq)
        # The message itself ends the typing line on the clients; the off frame is for safety.
        # If a newer message already has this persona due to speak again, they keep typing.
        self._current = None
        self._typing_frame(line.sender, line.sender in self._pending_typists())

    def request_params(self, plan: Plan) -> dict[str, Any]:
        tool = speak_tool(plan)
        return {
            "model": self.model,
            "max_tokens": MAX_TOKENS,
            "system": [{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
            "tools": [tool],
            "tool_choice": {"type": "tool", "name": tool["name"], "disable_parallel_tool_use": True},
            "thinking": {"type": "disabled"},
            "messages": [
                {"role": "user", "content": render_turn(self.rt.state, plan, self.activity, self.rt.now())}
            ],
        }

    async def _call(self, plan: Plan) -> Line | None:
        self.calls += 1
        response = await self.client.messages.create(**self.request_params(plan))
        return parse_line(response, plan)
