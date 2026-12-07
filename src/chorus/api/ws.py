"""WebSocket fan-out (spec 7): the backlog after `since`, then live events, one JSON event
per text frame. An idle connection gets a `{"type": "ping"}` frame every 15 s."""
from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from chorus.engine import Engine

PING_INTERVAL_S = 15.0
UNKNOWN_CHAT = 4404


async def _drain(ws: WebSocket) -> None:
    """Read until the client goes away. Clients send nothing we act on."""
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):
        while True:
            await ws.receive_text()


async def stream_chat(ws: WebSocket, engine: Engine, chat_id: str, since: int = 0, ping_s: float = PING_INTERVAL_S) -> None:
    await ws.accept()
    if chat_id not in engine.chats:
        await ws.close(code=UNKNOWN_CHAT, reason="unknown chat")
        return
    queue: asyncio.Queue[Any] = asyncio.Queue()
    # Subscribe and read the backlog with no await in between: every event is in exactly one
    # of the two, so nothing is missed and nothing is sent twice.
    unsubscribe = engine.subscribe(queue.put_nowait, chat_id)
    unsubscribe_frames = engine.subscribe_frames(queue.put_nowait, chat_id)
    backlog = engine.events(chat_id, since)
    reader = asyncio.get_running_loop().create_task(_drain(ws))
    last = since
    try:
        for row in backlog:
            await ws.send_text(json.dumps(row, separators=(",", ":")))
            last = row["eid"]
        while not reader.done():
            getter = asyncio.ensure_future(queue.get())
            done, _ = await asyncio.wait({getter, reader}, timeout=ping_s, return_when=asyncio.FIRST_COMPLETED)
            if getter not in done:
                getter.cancel()
                if reader in done:
                    break
                await ws.send_text(json.dumps({"type": "ping", "t": round(engine.now(), 3)}))
                continue
            e = getter.result()
            if isinstance(e, dict):  # a transient frame (typing): no eid, never replayed
                await ws.send_text(json.dumps(e, separators=(",", ":")))
                continue
            if e.eid > last:
                last = e.eid
                await ws.send_text(e.model_dump_json())
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        unsubscribe()
        unsubscribe_frames()
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
