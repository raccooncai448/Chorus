"""FastAPI routes and static files (spec 7).

    app = create_app()                       # settings from .env; the server's entry point
    app = create_app(settings, db_path=":memory:", probe_live=False)     # tests

The lifespan owns the Engine: it starts from a fresh database unless `recover` is set, probes
the model API when a key is present. Environment (set by `chorus serve`): CHORUS_RECOVER,
CHORUS_STATIC, CHORUS_DB, CHORUS_MOCK, CHORUS_TRACES.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse

from chorus import live as live_mod
from chorus.api import schemas
from chorus.api.ws import stream_chat
from chorus.config import Settings, load_settings
from chorus.coworkers import NAMES, CoworkerSim
from chorus.engine import Engine
from chorus.ingest import BadMessage
from chorus.player import LiveKit, ScenarioPlayer
from chorus.scenarios import Scenario, load_all

log = logging.getLogger("chorus.api")
ROOT = Path(__file__).resolve().parents[3]
DEFAULT_STATIC = ROOT / "web" / "dist"
DEFAULT_TRACES = ROOT / "traces"


def _flag(name: str) -> bool:
    return os.environ.get(name, "").lower() in ("1", "true", "yes")


def remove_db(path: str) -> None:
    """A fresh database: drop the SQLite file and its journal files."""
    if path == ":memory:":
        return
    for suffix in ("", "-wal", "-shm", "-journal"):
        with contextlib.suppress(FileNotFoundError):
            os.remove(path + suffix)


def split_trace_name(name: str) -> tuple[str, str]:
    """'worked_example.mock' -> ('worked_example', 'mock')."""
    scenario, _, tag = name.rpartition(".")
    return (scenario, tag) if scenario else (name, "")


class TraceLibrary:
    """traces/<scenario>.<tag>.jsonl, listed with event counts and durations (cached by mtime)."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._cache: dict[str, tuple[float, schemas.TraceInfo]] = {}

    def path(self, name: str) -> Path | None:
        if not name or "/" in name or "\\" in name or name.startswith("."):
            return None
        p = self.directory / f"{name}.jsonl"
        return p if p.is_file() else None

    def info(self, p: Path) -> schemas.TraceInfo:
        mtime = p.stat().st_mtime
        hit = self._cache.get(p.name)
        if hit is not None and hit[0] == mtime:
            return hit[1]
        n, first, last = 0, 0.0, 0.0
        with open(p, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                t = float(json.loads(line).get("t", 0.0))
                if n == 0:
                    first = t
                last = t
                n += 1
        scenario, tag = split_trace_name(p.stem)
        info = schemas.TraceInfo(name=p.stem, scenario=scenario, tag=tag, events=n, duration_s=round(last - first, 3))
        self._cache[p.name] = (mtime, info)
        return info

    def list(self) -> list[schemas.TraceInfo]:
        if not self.directory.is_dir():
            return []
        return [self.info(p) for p in sorted(self.directory.glob("*.jsonl"))]

    def read(self, name: str) -> schemas.TraceOut | None:
        p = self.path(name)
        if p is None:
            return None
        with open(p, encoding="utf-8") as f:
            events = [json.loads(line) for line in f if line.strip()]
        scenario, tag = split_trace_name(name)
        return schemas.TraceOut(name=name, scenario=scenario, tag=tag, events=events)


class Server:
    """Everything the routes share. Built in the lifespan, inside the running loop."""

    def __init__(self, settings: Settings, engine: Engine, traces: TraceLibrary) -> None:
        self.settings = settings
        self.engine = engine
        self.traces = traces
        self.live_status = live_mod.LiveStatus(False, "ANTHROPIC_API_KEY is not set; live mode is unavailable.")
        self.kit: LiveKit | None = None
        self.scenarios: dict[str, Scenario] = {}
        self.players: list[ScenarioPlayer] = []

    def require_live(self) -> LiveKit:
        if self.kit is None or not self.live_status.available:
            raise HTTPException(409, f"Live mode is unavailable: {self.live_status.detail}")
        return self.kit

    @property
    def coworkers_available(self) -> bool:
        return self.kit is not None and self.live_status.available

    def coworker_client(self) -> Any:
        if self.kit is None or not self.live_status.available:
            raise HTTPException(409, f"Simulated co-workers are unavailable: {self.live_status.detail}")
        return self.kit.client

    def set_coworkers(self, rt: Any, activity: str) -> None:
        """Set a chat's co-worker level, creating its sim on first use. 409 if unavailable."""
        if rt.coworkers is None:
            if activity == "off":
                return
            rt.coworkers = CoworkerSim(rt, self.coworker_client(), rt.settings.COWORKER_MODEL)
        elif activity != "off":
            self.coworker_client()
        rt.coworkers.set_activity(activity)

    def coworkers_out(self, rt: Any) -> schemas.CoworkersOut:
        activity = rt.coworkers.activity if rt.coworkers is not None else "off"
        return schemas.CoworkersOut(activity=activity, names=list(NAMES), available=self.coworkers_available)


def create_app(
    settings: Settings | None = None,
    *,
    db_path: str | None = None,
    recover: bool | None = None,
    static_dir: str | Path | None = None,
    traces_dir: str | Path | None = None,
    probe_live: bool | None = None,
    ping_s: float | None = None,
) -> FastAPI:
    cfg = settings or load_settings()
    do_recover = _flag("CHORUS_RECOVER") if recover is None else recover
    do_probe = (not _flag("CHORUS_MOCK")) if probe_live is None else probe_live
    path = db_path or os.environ.get("CHORUS_DB") or cfg.DB_PATH
    static = Path(static_dir or os.environ.get("CHORUS_STATIC") or DEFAULT_STATIC)
    library = TraceLibrary(Path(traces_dir or os.environ.get("CHORUS_TRACES") or DEFAULT_TRACES))

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if path != ":memory:":
            if not do_recover:
                remove_db(path)
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        engine = Engine(cfg, mode="mock", db_path=path, recover=do_recover)
        srv = Server(cfg, engine, library)
        app.state.server = srv
        if not do_probe:
            srv.live_status = live_mod.LiveStatus(False, "The server was started in mock mode.")
        else:
            srv.live_status = await live_mod.probe(cfg)  # also the market-data key and the tool sandbox
            if srv.live_status.available:
                srv.kit = LiveKit.create(cfg)
        log.info("%s", srv.live_status.detail)
        if not srv.live_status.available:
            log.warning("Live mode is off: scenarios and chats run in mock mode only.")
        try:
            all_scenarios = load_all()
        except Exception:
            log.exception("could not load the scenarios")
            all_scenarios = []
        srv.scenarios = {s.name: s for s in all_scenarios}
        if do_recover:
            recovered = engine.recover_chats(**_recovery_kwargs(srv.kit))
            log.info("recovered %d chat(s) from %s", len(recovered), path)
        try:
            yield
        finally:
            for p in srv.players:
                p.cancel()
            await engine.shutdown()
            if srv.kit is not None:
                await srv.kit.close()

    app = FastAPI(title="Chorus", lifespan=lifespan)

    def server() -> Server:
        return app.state.server  # type: ignore[no-any-return]

    def chat(chat_id: str) -> Any:
        rt = server().engine.chats.get(chat_id)
        if rt is None:
            raise HTTPException(404, f"Unknown chat {chat_id}")
        return rt

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        parts = []
        for err in exc.errors():
            where = ".".join(str(x) for x in err.get("loc", ()) if x != "body")
            parts.append(f"{where}: {err.get('msg', 'invalid')}" if where else str(err.get("msg", "invalid")))
        return JSONResponse({"detail": "; ".join(parts) or "invalid request"}, status_code=400)

    # ---- config, chats ----

    @app.get("/api/config", response_model=schemas.ConfigOut)
    async def get_config() -> schemas.ConfigOut:
        srv = server()
        return schemas.ConfigOut(
            live_available=srv.live_status.available,
            live_detail=srv.live_status.detail,
            router_model=srv.settings.ROUTER_MODEL,
            agent_model=srv.settings.AGENT_MODEL,
            coworkers_available=srv.coworkers_available,
            coworker_model=srv.settings.COWORKER_MODEL,
            market_data=srv.live_status.market_data,  # type: ignore[arg-type]
            market_data_detail=srv.live_status.market_data_detail,
            sandbox=srv.live_status.sandbox,  # type: ignore[arg-type]
            defaults=srv.settings.public(),
        )

    @app.post("/api/chats", status_code=201, response_model=schemas.ChatOut)
    async def create_chat(body: schemas.CreateChatIn) -> schemas.ChatOut:
        srv = server()
        kwargs: dict[str, Any] = {}
        if body.mode == "live":
            kwargs = srv.require_live().chat_kwargs()
        if body.coworkers != "off":
            srv.coworker_client()  # 409 before anything is created
        overrides = body.overrides
        if body.mode == "live":  # real tools can run long: stop them the moment the request changes
            overrides = {"PREEMPT_TOOLS": True, **(body.overrides or {})}
        try:
            rt = srv.engine.create_chat(overrides=overrides, mode=body.mode, **kwargs)
        except ValueError as e:  # unknown or invalid settings
            raise HTTPException(400, _short(e)) from None
        srv.set_coworkers(rt, body.coworkers)
        return schemas.ChatOut(chat_id=rt.chat_id)

    @app.delete("/api/chats/{chat_id}", status_code=204)
    async def delete_chat(chat_id: str) -> Response:
        """Reset: stop the chat's co-workers, router and agents. Its events stay in the database."""
        srv = server()
        chat(chat_id)
        for p in srv.players:
            if any(c.chat_id == chat_id for c in p.chats):
                p.cancel()
        await srv.engine.close_chat(chat_id)
        return Response(status_code=204)

    @app.get("/api/chats/{chat_id}/coworkers", response_model=schemas.CoworkersOut)
    async def get_coworkers(chat_id: str) -> schemas.CoworkersOut:
        return server().coworkers_out(chat(chat_id))

    @app.put("/api/chats/{chat_id}/coworkers", response_model=schemas.CoworkersOut)
    async def put_coworkers(chat_id: str, body: schemas.CoworkersIn) -> schemas.CoworkersOut:
        srv, rt = server(), chat(chat_id)
        srv.set_coworkers(rt, body.activity)
        return srv.coworkers_out(rt)

    @app.post("/api/chats/{chat_id}/messages", status_code=201, response_model=schemas.MessageOut)
    async def post_message(chat_id: str, body: schemas.MessageIn) -> schemas.MessageOut:
        rt = chat(chat_id)
        logged: list[int] = []

        def on_event(e: Any) -> None:
            if e.type == "message_logged":
                logged.append(e.eid)

        unsubscribe = rt.engine.subscribe(on_event, chat_id)
        try:
            msg = rt.post_message(body.sender, body.text, body.reply_to, body.broadcast)
        except BadMessage as e:
            raise HTTPException(400, str(e)) from None
        finally:
            unsubscribe()
        return schemas.MessageOut(seq=msg.seq, eid=logged[0] if logged else 0)

    @app.get("/api/chats/{chat_id}/events", response_model=schemas.EventsOut)
    async def get_events(chat_id: str, since: int = 0) -> schemas.EventsOut:
        chat(chat_id)
        return schemas.EventsOut(events=server().engine.events(chat_id, since))

    @app.post("/api/chats/{chat_id}/agents/{agent_id}/kill", status_code=204)
    async def kill_agent(chat_id: str, agent_id: str) -> Response:
        if not chat(chat_id).kill_agent(agent_id):
            raise HTTPException(404, f"No running agent {agent_id} in chat {chat_id}")
        return Response(status_code=204)

    @app.websocket("/ws/chats/{chat_id}")
    async def ws_chat(ws: WebSocket, chat_id: str, since: int = 0) -> None:
        kwargs = {} if ping_s is None else {"ping_s": ping_s}
        await stream_chat(ws, server().engine, chat_id, since, **kwargs)

    # ---- scenarios ----

    @app.get("/api/scenarios", response_model=list[schemas.ScenarioOut])
    async def get_scenarios() -> list[schemas.ScenarioOut]:
        srv = server()
        out = []
        for sc in srv.scenarios.values():
            out.append(
                schemas.ScenarioOut(
                    name=sc.name, description=sc.description, people=sc.people, duration_s=sc.duration_s,
                    live_ok=sc.live_ok,
                )
            )
        return out

    @app.post("/api/scenarios/{name}/run", status_code=201, response_model=schemas.ChatOut)
    async def run_scenario(name: str, body: schemas.RunIn) -> schemas.ChatOut:
        srv = server()
        sc = srv.scenarios.get(name)
        if sc is None:
            raise HTTPException(404, f"Unknown scenario {name}")
        kit = None
        if body.mode == "live":
            if not sc.live_ok:
                raise HTTPException(400, f"Scenario {name} scripts failures and cannot run live")
            kit = srv.require_live()
        player = ScenarioPlayer(
            srv.engine, sc, mode=body.mode, speed=body.speed or 1.0, serial=body.serial, live=kit
        )
        try:
            player.start()
        except ValueError as e:
            raise HTTPException(400, _short(e)) from None
        srv.players = [p for p in srv.players if p.task is not None and not p.task.done()] + [player]
        return schemas.ChatOut(chat_id=player.chat_id)

    # ---- traces ----

    @app.get("/api/traces", response_model=list[schemas.TraceInfo])
    async def get_traces() -> list[schemas.TraceInfo]:
        return server().traces.list()

    @app.get("/api/traces/{name}", response_model=schemas.TraceOut)
    async def get_trace(name: str) -> schemas.TraceOut:
        trace = server().traces.read(name)
        if trace is None:
            raise HTTPException(404, f"Unknown trace {name}")
        return trace

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
    async def no_such_route(rest: str) -> Response:
        raise HTTPException(404, f"No such API route: /api/{rest}")

    # ---- the built web app, with a fallback to index.html for client-side routes ----

    if (static / "index.html").is_file():
        root = static.resolve()

        @app.get("/{rest:path}", include_in_schema=False)
        async def spa(rest: str) -> Response:
            target = (root / rest).resolve()
            if rest and target.is_file() and root in target.parents:
                return FileResponse(target)
            if rest.startswith("ws/"):
                raise HTTPException(404, "Not found")
            return FileResponse(root / "index.html", headers={"Cache-Control": "no-cache"})

    return app


def _recovery_kwargs(kit: LiveKit | None) -> dict[str, Any]:
    """Factories for recovered chats, chosen per chat by the mode it started in. A recovered
    scenario chat has lost its player: it continues with the heuristic and default scripts."""
    if kit is None:
        return {}
    from chorus.engine import default_brain_factory, default_classifier_factory

    def classifier_factory(rt: Any) -> Any:
        return kit.classifier if rt.mode == "live" else default_classifier_factory(rt)

    def brain_factory(rt: Any, agent: Any) -> Any:
        return kit.brain_factory(rt, agent) if rt.mode == "live" else default_brain_factory(rt, agent)

    return {"classifier_factory": classifier_factory, "brain_factory": brain_factory, "tool_runner": kit.tool_runner}


def _short(e: Exception) -> str:
    return " ".join(str(e).split())[:300]
