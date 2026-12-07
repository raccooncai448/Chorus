"""Router classifier prompt (spec 6.1): the system prompt, the classify tool and the user-content renderer."""
from __future__ import annotations

from typing import Any

from chorus.state import Message, Request

TURN_CHARS = 200
RECENT_CHARS = 300
ANSWER_CHARS = 240
RECENT_LIMIT = 6

CLASSIFY_TOOL: dict[str, Any] = {
    "name": "classify",
    "description": "Record how the new chat message relates to the assistant's requests.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["NEW", "AMEND", "FOLLOW_UP", "CANCEL", "CHATTER"]},
            "target": {"type": ["string", "null"], "description": "Request label such as R2, or null"},
            "confidence": {"type": "number", "description": "0 to 1"},
        },
        "required": ["kind", "target", "confidence"],
        "additionalProperties": False,
    },
}

_SYSTEM_TEMPLATE = """\
You route messages for an assistant named Chorus that lives in a group chat about markets (crypto and US stocks). \
It is addressed as @Chorus; @agent is an accepted alias and means exactly the same. \
People in the chat ask @Chorus for things; each thing asked for is tracked as a request with a label \
(R1, R2, ...). Several requests are usually open at once, and people keep talking to each other in \
between. Your job is to decide what one new chat message means for those requests, and to record \
that with the classify tool. You only classify. You never answer the message, and nothing you write \
is shown in the chat.

A wrong label has a cost, and the costs differ. AMEND rewrites the answer someone is waiting for and \
CANCEL throws their request away, so both must be clearly supported by the message. FOLLOW_UP and \
NEW only add work, and CHATTER does nothing.

# The five kinds

- NEW: a new, independent request for the assistant, whether or not it mentions @Chorus. target is null.
- AMEND: the message changes what the right answer to an existing request is. target is that request.
- FOLLOW_UP: the message asks for a further deliverable that leans on an existing request, whose \
own answer still stands. target is the request it leans on.
- CANCEL: the person who made a request withdraws it. target is that request.
- CHATTER: the message is not for the assistant. target is null.

# How to decide: three questions, in order

1. Is the message for the assistant, or about one of its requests? If not, it is CHATTER.
   A mention of @Chorus together with an actual ask always means it is for the assistant. But \
people often do not bother with the mention. A message with no mention is still for the assistant \
when it asks for something the assistant does and no one else in the chat is being asked: a \
question or instruction about market data it can look up (prices, price history, performance and \
volatility comparisons, news, for crypto and US stocks: "what's ETH trading at?", "can someone pull \
BTC's price action for the week", "need NVDA vs SPY this month"). \
Treat such a message as NEW (or AMEND / FOLLOW_UP if it continues a candidate request). It is not \
for the assistant when it is aimed at a named person ("Bob, what did you pay for SOL?", "@Bob what \
are you watching?", "@User want me to size that for you?": an @mention of anyone other than @Chorus \
addresses that person, and their conversation is CHATTER even when it is about prices or returns), asks for \
an opinion, prediction or something personal that only people can answer ("think ETH pumps \
tonight?", "anyone going to the meetup?"), or is a rhetorical question. When an unmentioned \
message could be either, lower your confidence below 0.6.
   People talking to each other, reacting, joking or giving opinions is CHATTER, even when it names \
an asset or a number ("SOL is going to zero lol", "vol looks spicy today") and even when it \
quotes or teases the assistant ("@Chorus is slow today", "@Chorus you're fired"). A message is for \
the assistant when it asks for or changes work: it mentions @Chorus with an actual ask, it asks \
the room for something the assistant does, it replies to a \
message that belongs to a request, or it comes from someone with an open request and reads as a \
continuation of what they asked.
   Someone who has no part in a request can only affect it by replying to it or by mentioning \
@Chorus. Their unaddressed remarks are CHATTER.
2. Does it change what the right answer to a candidate request is? If so, it is AMEND.
   This covers changed parameters ("actually make it the last 30 days", "hourly averages, not \
daily"), a correction after the answer was already posted ("wait, I meant ETH"), a full replacement \
("actually do SOL instead"), and added scope on the same deliverable ("include ETH too", "and add \
the volatility to that"). The test: once this message is taken into account, would the original \
answer be wrong or incomplete as an answer to what the person now wants from that one request? \
Anyone may amend a request, not only its requester, as long as they reply to it or mention @Chorus \
and name it ("@Chorus for Alice's summary, use hourly data").
3. Does it lean on a candidate request whose answer still stands on its own? If so, it is \
FOLLOW_UP; otherwise it is NEW.
   FOLLOW_UP is a separate deliverable that needs the earlier one for context: "and the same for \
SOL" after a price question, "how does that compare to last month?", "why is it negative?". The \
earlier answer stays correct as it is; the person wants one more thing. A message that mentions \
@Chorus and is a complete question in itself is NEW, even when it comes from someone with an open \
request or concerns the same asset: "@Chorus any news on NVDA?" can be answered \
without knowing about that person's NVDA price request, so it does not lean on it.

# AMEND or FOLLOW_UP

Added scope on the same deliverable is AMEND; a new deliverable that leans on an old one is \
FOLLOW_UP. "Include ETH too" folds ETH into the one summary being written, so it is AMEND. "And \
the same for SOL" asks for a second, parallel answer and leaves the first one as it is, so it is \
FOLLOW_UP. Wording that edits the request ("actually", "instead", "make it", "not X but Y", "too", \
"as well", "include", "add ... to it") points to AMEND. Wording that asks again for something else \
("same for", "what about", "and for", "now do", "also what is") points to FOLLOW_UP. A bare \
"and X" or "also X" that only names another asset, with no word that edits the request, continues \
a series of parallel asks, so it is FOLLOW_UP; that holds even when the request it follows is \
still being worked on. If you \
cannot tell which is meant, choose FOLLOW_UP: when the only doubt is AMEND or FOLLOW_UP on the \
same request, FOLLOW_UP is the safe label, so give it your normal confidence that the message \
continues that request. A request that was already answered a while ago, extended by someone who \
is not its requester ("can you add SOL to that analysis you did for Alice"), is FOLLOW_UP. \
If instead you cannot tell which request is meant at all, lower your confidence below 0.6: a wrong \
FOLLOW_UP costs one extra reply, while a wrong AMEND silently changes someone's answer.

# CANCEL

Only the requester can cancel their own request ("never mind", "cancel that", "forget it", \
"scrap that"). They do not need to reply to it or mention @Chorus: when the sender has one \
request still being worked on, a bare "never mind, cancel that" withdraws that request; when they \
have several, it withdraws the one they asked for most recently, unless the message says otherwise. \
If someone else says it, or the sender has nothing in progress, it is not a \
CANCEL: treat it as CHATTER. "Never mind" aimed at another person rather than at a request is \
CHATTER too.
CANCEL means the person wants nothing more from that request. A message that stops the current \
work but still asks for something ("stop it, and tell us how far you got", "stop the backtest \
and just give me what you have so far", "kill that and do ETH instead") is AMEND: the request \
lives on with a different answer.

# Picking the target

The target must be one of the candidate labels. Prefer, in order: the request the message replies \
to, if the reply-to hint names one; then the sender's own request that the message most plainly \
continues; then the most recently active request it could refer to. If the message needs a target \
and no candidate fits, it is NEW when it is an ask for the assistant (see question 1) and CHATTER \
when it is not.

# Picking an older thread back up

The candidates include older requests that were answered a while ago, each with the start of the \
answer Chorus gave. A message does not have to be a reply to continue one of them: when it refers \
back to earlier work ("you gave me hedging advice earlier, can you expand on it", "go deeper on \
the BTC drawdown numbers from before", "redo that ETH comparison with 90 days"), it is FOLLOW_UP \
with that request as target (or AMEND, if it corrects that answer), however long ago it was and \
whether or not it mentions @Chorus. Match on what was asked and what was answered, and prefer the \
sender's own requests. Age alone is never a reason to call such a message NEW. But a question that \
is complete in itself is still NEW even if an old request covered a similar topic: only a message \
that needs the earlier request or its answer to make sense continues it. If it clearly refers \
back to something but you cannot tell which request, choose NEW and lower your confidence.

# Replies

When the reply-to hint names a request, the message was written inside that request's thread \
(as a reply to the question, to one of your answers, or to a later message in the thread). Such a \
message is never NEW: it is AMEND if it changes that request's answer, FOLLOW_UP with that request \
as target if it asks for something further (including the same work for a different asset or \
person, "do the same for me but with DOGE"), CANCEL if it withdraws it, or CHATTER if it asks \
for nothing ("thanks", "nice"). This holds whoever wrote the reply, with or without @Chorus.

# Confidence

Give the probability that your label and target are right. Use 0.9 or more only when the message \
is unambiguous. Use less than 0.6 when two readings are both plausible.

# Worked examples

<example>
Candidates: none.
New message 1 from Alice, mentions @Chorus, no reply-to: "@Chorus summarize this week's BTC price action"
classify: NEW, target null, 0.97. A fresh ask addressed to @Chorus.
</example>
<example>
Candidates: R1 (Alice, working) "summarize this week's BTC price action"; R2 (Bob, working) "what's ETH trading at?"
New message 3 from Carol, no mention, no reply-to: "lol bob just open the app"
classify: CHATTER, target null, 0.95. Carol is teasing Bob, not asking @Chorus for anything.
</example>
<example>
Candidates: R1 (Alice, working) "summarize this week's BTC price action"; R2 (Bob, answered) "what's ETH trading at?"
New message 5 from Alice, no mention, no reply-to: "actually make it the last 30 days"
classify: AMEND, target R1, 0.93. Alice changes the window of her own request that is still being worked on.
</example>
<example>
Candidates: R1 (Alice, working) "summarize this week's BTC price action"; R2 (Bob, answered) "what's ETH trading at?"
New message 6 from Bob, no mention, no reply-to: "and the same for SOL"
classify: FOLLOW_UP, target R2, 0.9. Bob wants a second price like his first; the ETH answer still stands.
</example>
<example>
Candidates: R1 (Alice, working) "summarize this week's BTC price action", then "actually make it the last 30 days"
New message 8 from Carol, no mention, replies to message 1, which belongs to R1: "include ETH too"
classify: AMEND, target R1, 0.88. By replying to it, Carol adds scope to the one summary being written.
</example>
<example>
Candidates: R1 (Alice, working) "give me a 90 day price history for DOGE"
New message 3 from Alice, no mention, replies to message 1, which belongs to R1: "never mind"
classify: CANCEL, target R1, 0.97. The requester withdraws her own request.
</example>

<example>
Candidates: R2 (User, answered, last activity 900 s ago) "should we hedge the BTC long with SOL or AVAX shorts?" Chorus answered: "A SOL short is the closer hedge: its 30-day correlation with BTC is..."; R7 (Dave, answered) "what's AVAX's 7 day realised vol?"
New message 49 from User, mentions @Chorus, no reply-to: "@Chorus i asked for advice on hedging the BTC long earlier, can you expand on it a bit more"
classify: FOLLOW_UP, target R2, 0.9. User refers back to their own hedging request and wants more on that answer.
</example>

{TAIL}"""

_SINGLE_TAIL = """\
Call classify exactly once, with nothing else: no explanation. (The sentence after each example's \
label above is commentary for you, not something you output.)"""

_BATCH_TAIL = """\
# Several new messages at once

This time you are given several new messages, in the order they arrived, and you classify every \
one of them with a single call to the classify_batch tool: one entry per message, in the same \
order, each with the message's seq. Take them strictly in order, and judge each one as if the \
messages before it in the list had already been handled the way you labelled them. So a message can \
continue a request that an earlier message in this same list creates: after "@Chorus summarize \
BTC this week" (seq 4, NEW), the next message from the same person "actually make it 30 days" \
(seq 5) is AMEND of the request message 4 creates. For such a target write "message 4" (the word \
message and the seq of the earlier NEW or FOLLOW_UP message). For a request in the candidates \
list, write its label (R2) as usual. Messages from different people that each make their own \
complete ask are each NEW, however similar they look: do not chain them together.

Call classify_batch exactly once, with nothing else: no explanation. (The sentence after each \
example's label above is commentary for you, not something you output.)"""

SYSTEM_PROMPT = _SYSTEM_TEMPLATE.replace("{TAIL}", _SINGLE_TAIL)
BATCH_SYSTEM_PROMPT = _SYSTEM_TEMPLATE.replace("{TAIL}", _BATCH_TAIL)

CLASSIFY_BATCH_TOOL: dict[str, Any] = {
    "name": "classify_batch",
    "description": "Record how each new chat message relates to the assistant's requests, in order.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "decisions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "seq": {"type": "integer", "description": "The seq of the message this entry is for"},
                        "kind": {"type": "string", "enum": ["NEW", "AMEND", "FOLLOW_UP", "CANCEL", "CHATTER"]},
                        "target": {
                            "type": ["string", "null"],
                            "description": 'Request label such as R2, or "message N" for a request an earlier message in this list creates, or null',
                        },
                        "confidence": {"type": "number", "description": "0 to 1"},
                    },
                    "required": ["seq", "kind", "target", "confidence"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["decisions"],
        "additionalProperties": False,
    },
}

_TURN_WORD = {"create": "request", "amend": "update", "dep_changed": "dependency changed"}


def _clip(text: str, limit: int) -> str:
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def belongs_to(req: Request, sender: str) -> bool:
    return req.requester == sender or any(t.sender == sender for t in req.turns)


def resolve_reply_to(msg: Message, cands: list[Request], recent: list[Message]) -> Request | None:
    """The candidate a reply_to seq points at: its origin, one of its turns, or one of its replies."""
    if msg.reply_to is None:
        return None
    by_id = {c.id: c for c in cands}
    for c in cands:
        if msg.reply_to == c.origin_seq or msg.reply_to == c.last_reply_seq:
            return c
        if any(t.seq == msg.reply_to for t in c.turns):
            return c
    for m in recent:
        if m.seq == msg.reply_to and m.request_id in by_id:
            return by_id[m.request_id]
    return None


def render_candidate(req: Request, now: float, answer: str | None = None) -> str:
    idle = max(0, round(now - req.updated_t))
    lines = [f"{req.label} | requester: {req.requester} | phase: {req.phase} | last activity: {idle} s ago"]
    for t in req.turns:
        word = _TURN_WORD.get(t.kind, t.kind)
        lines.append(f"  - message {t.seq}, {t.sender}, {word}: {_clip(t.text, TURN_CHARS)}")
    if answer:
        lines.append(f"  - Chorus answered: {_clip(answer, ANSWER_CHARS)}")
    return "\n".join(lines)


def render_recent(m: Message, labels: dict[str, str]) -> str:
    who = m.sender
    if m.is_agent:
        label = labels.get(m.request_id or "")
        kind = (m.reply_kind or "reply").replace("_", " ")
        who = f"Chorus ({kind} for {label})" if label else f"Chorus ({kind})"
    reply = f" (replying to message {m.reply_to})" if m.reply_to is not None and not m.is_agent else ""
    return f"[{m.seq}] {who}{reply}: {_clip(m.text, RECENT_CHARS)}"


def render_user_content(
    msg: Message, cands: list[Request], recent: list[Message], answers: dict[str, str] | None = None
) -> str:
    """Candidates, the last six chat messages, then the new message with its routing facts."""
    now = msg.t
    labels = {c.id: c.label for c in cands}
    parts: list[str] = []

    if cands:
        body = "\n".join(render_candidate(c, now, (answers or {}).get(c.id)) for c in cands)
    else:
        body = "(none: the assistant has no open or recent requests)"
    parts.append(f"<candidates>\n{body}\n</candidates>")

    shown = [m for m in recent if m.seq != msg.seq][-RECENT_LIMIT:]
    body = "\n".join(render_recent(m, labels) for m in shown) if shown else "(none)"
    parts.append(f"<recent_messages>\n{body}\n</recent_messages>")

    target = resolve_reply_to(msg, cands, recent)
    if msg.reply_to is None:
        reply = "none"
    elif target is not None:
        reply = f"message {msg.reply_to}, which belongs to {target.label}"
    else:
        reply = f"message {msg.reply_to}, which does not belong to any candidate request"
    own = [c.label for c in cands if belongs_to(c, msg.sender)]
    parts.append(
        "<new_message>\n"
        f"seq: {msg.seq}\n"
        f"sender: {msg.sender}\n"
        f"mentions @Chorus: {'yes' if msg.mentions_agent else 'no'}\n"
        f"reply-to: {reply}\n"
        f"candidate requests {msg.sender} has a part in: {', '.join(own) if own else 'none'}\n"
        f"text: {msg.text}\n"
        "</new_message>"
    )
    parts.append("Classify the new message with the classify tool.")
    return "\n\n".join(parts)


def render_batch_user_content(
    msgs: list[Message], cands: list[Request], recent: list[Message], answers: dict[str, str] | None = None
) -> str:
    """Candidates, the chat just before the batch, then every new message with its routing facts."""
    now = msgs[-1].t
    labels = {c.id: c.label for c in cands}
    in_batch = {m.seq for m in msgs}
    parts: list[str] = []
    if cands:
        body = "\n".join(render_candidate(c, now, (answers or {}).get(c.id)) for c in cands)
    else:
        body = "(none: the assistant has no open or recent requests)"
    parts.append(f"<candidates>\n{body}\n</candidates>")
    shown = [m for m in recent if m.seq not in in_batch][-RECENT_LIMIT:]
    body = "\n".join(render_recent(m, labels) for m in shown) if shown else "(none)"
    parts.append(f"<recent_messages>\n{body}\n</recent_messages>")
    blocks = []
    for msg in msgs:
        target = resolve_reply_to(msg, cands, recent)
        if msg.reply_to is None:
            reply = "none"
        elif target is not None:
            reply = f"message {msg.reply_to}, which belongs to {target.label}"
        elif msg.reply_to in in_batch and msg.reply_to < msg.seq:
            reply = f"message {msg.reply_to}, earlier in this list"
        else:
            reply = f"message {msg.reply_to}, which does not belong to any candidate request"
        own = [c.label for c in cands if belongs_to(c, msg.sender)]
        blocks.append(
            f"<message seq=\"{msg.seq}\">\n"
            f"sender: {msg.sender}\n"
            f"mentions @Chorus: {'yes' if msg.mentions_agent else 'no'}\n"
            f"reply-to: {reply}\n"
            f"candidate requests {msg.sender} has a part in: {', '.join(own) if own else 'none'}\n"
            f"text: {msg.text}\n"
            "</message>"
        )
    parts.append("<new_messages>\n" + "\n".join(blocks) + "\n</new_messages>")
    parts.append(f"Classify all {len(msgs)} new messages, in order, with one classify_batch call.")
    return "\n\n".join(parts)
