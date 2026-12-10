"""Authenticated HTTP interface and local dispatch-worker lifecycle."""
import asyncio
import base64
from contextlib import asynccontextmanager, nullcontext
from html import escape
import hmac
import json
from pathlib import Path
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse, Response
import os
from threading import Lock
from time import monotonic
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from voice_agent.domain import Conflict, Missing
from voice_agent.infrastructure.llm.chat import FallbackModel
from voice_agent.infrastructure.workers.dispatch import dispatch_jobs
from voice_agent.infrastructure.workers.lease import dispatcher_lease


class StartRequest(BaseModel):
    """Specifies the session timezone and a retry-safe client command ID."""

    model_config = ConfigDict(extra="forbid")
    timezone: str = Field(min_length=1, max_length=128)
    command_id: str = Field(min_length=1, max_length=128)


class TurnRequest(BaseModel):
    """Carries a text instruction bound to the revision the caller observed."""

    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=2000)
    revision: int = Field(ge=0)
    command_id: str = Field(min_length=1, max_length=128)


class RevisionRequest(BaseModel):
    """Names the observed session revision and retry-safe command identifier."""

    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    command_id: str = Field(min_length=1, max_length=128)


class DecisionRequest(RevisionRequest):
    """Approves or cancels the exact revision displayed to the caller."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["approve", "cancel"]


class SessionControl(RevisionRequest):
    """Binds an explicit session-management action to its observed revision and retry key."""

    action: Literal["rename", "archive", "unarchive", "fork", "delete", "permissions", "plan", "goal"]
    value: str = Field(default="", max_length=2000)



def create_app(harness, credentials, *, worker=True):
    """Build an API for a fixed mapping of authenticated actor names to bearer tokens."""
    if not credentials or len(set(credentials.values())) != len(credentials):
        raise ValueError("Configure distinct credentials for each actor.")
    if any(not token.isascii() or len(token) < 24 for token in credentials.values()):
        raise ValueError("Use an ASCII token of at least 24 characters per actor.")

    @asynccontextmanager
    async def lifespan(app):
        with (dispatcher_lease(harness.store.path) if worker else nullcontext()) as check_lease:
            if worker:
                harness.store.recover()
            if harness.exporter:
                harness.exporter.thread.start()
            stop = asyncio.Event()
            delivery = asyncio.create_task(harness.channels.deliver(stop)) if harness.channels and worker else None
            background = asyncio.create_task(dispatch_jobs(harness, stop, check_lease)) if worker else None
            app.state.dispatch = background
            try:
                yield
            finally:
                stop.set()
                if peers:
                    await peers.close()
                tasks = [task for task in (delivery, background) if task is not None]
                try:
                    if tasks:
                        await asyncio.gather(*tasks)
                finally:
                    if harness.redis:
                        await harness.redis.aclose()
                    if harness.exporter:
                        harness.exporter.stop.set()
                        await asyncio.to_thread(harness.exporter.thread.join, 4)
                    harness.store.close()

    app = FastAPI(title=f"{harness.name} API", lifespan=lifespan)

    @app.get("/health/live", include_in_schema=False)
    def live_health():
        return {"status": "alive"}

    @app.get("/health/ready", include_in_schema=False)
    def ready_health():
        dispatch = app.state.dispatch
        if dispatch is not None and dispatch.done():
            raise HTTPException(503, "Dispatcher unavailable.")
        try:
            harness.store.ping()
        except Exception as exc:
            raise HTTPException(503, "Storage unavailable.") from exc
        return {"status": "ready"}

    if harness.channels:
        harness.channels.install(app)

    def authenticate(authorization: Annotated[str | None, Header()] = None):
        scheme, _, supplied = (authorization or "").partition(" ")
        if scheme.lower() == "bearer" and supplied.isascii():
            for actor, token in credentials.items():
                if hmac.compare_digest(supplied, token):
                    return actor
        raise HTTPException(401, "Bearer credential required.", headers={"WWW-Authenticate": "Bearer"})

    viewer = os.environ.get("VOICE_AGENT_VIEWER_TOKEN")
    if viewer and ("local" not in credentials or len(viewer) < 24 or not viewer.isascii() or viewer in credentials.values()):
        raise ValueError("Configure a distinct read-only token for the local service.")
    buckets = {}
    bucket_lock = Lock()

    def authorize(request: Request, authorization: Annotated[str | None, Header()] = None):
        supplied = (authorization or "").split(" ", 1)
        readonly = bool(viewer and len(supplied) == 2 and supplied[0].lower() == "bearer"
                        and supplied[1].isascii() and hmac.compare_digest(supplied[1], viewer))
        if readonly and request.method != "GET":
            raise HTTPException(403, "Read-only access.")
        actor = "local" if readonly else authenticate(authorization)
        with bucket_lock:
            now = monotonic()
            remaining, then = buckets.get((actor, readonly), (240, now))
            remaining = min(240, remaining + (now - then) * 20)
            if remaining < 1:
                raise HTTPException(429, "Request rate exceeded.")
            buckets[(actor, readonly)] = (remaining - 1, now)
        return actor

    actor_dep = Depends(authorize)
    assets = Path(__file__).resolve().parents[2] / "_frontend"
    if not assets.is_dir():
        assets = Path(__file__).resolve().parents[4] / "frontend"
    @app.get("/assets/app.js", include_in_schema=False)
    def dashboard_script():
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/assets/dashboard/app.js")

    @app.get("/assets/app.css", include_in_schema=False)
    def dashboard_styles():
        return FileResponse(assets / "dashboard/app.css")

    @app.get("/assets/capture.js", include_in_schema=False)
    def capture_script():
        return FileResponse(assets / "audio/capture.js")

    @app.get("/", include_in_schema=False)
    @app.get("/assets/dashboard/index.html", include_in_schema=False)
    def workspace():
        template = (assets / "dashboard/index.html").read_text(encoding="utf-8")
        return HTMLResponse(template.replace("{{agent_name}}", escape(harness.name)))

    app.mount("/assets", StaticFiles(directory=assets), name="assets")


    @app.exception_handler(ValueError)
    async def invalid(request: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=409 if isinstance(exc, Conflict) else 422)

    @app.exception_handler(Missing)
    async def missing(request: Request, exc: Missing):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    from voice_agent.presentation.websocket.speech import install_speech
    peers = install_speech(app, harness, authenticate, actor_dep)
    from voice_agent.infrastructure.telephony.twilio_voice import install_telephony
    install_telephony(app, harness)

    @app.get("/metrics")
    def metrics(actor: str = actor_dep):
        lines = ["# TYPE voice_agent_sessions gauge"]
        for status, total in harness.store.counts(actor).items():
            lines.append(f'voice_agent_sessions{{status="{status}"}} {total}')
        if harness.exporter:
            lines.append(f"voice_agent_trace_drops_total {harness.exporter.dropped}")
        return Response(content="\n".join(lines)+"\n", media_type="text/plain")

    @app.get("/configuration")
    def configuration(actor: str = actor_dep):
        settings = harness.model.settings() if isinstance(harness.model, FallbackModel) else {}
        return {"name": harness.name, **harness.profile, **settings}

    @app.get("/models")
    def model_providers(actor: str = actor_dep):
        if isinstance(harness.model, FallbackModel) and harness.model.catalog:
            return harness.model.catalog.describe()
        return []

    @app.get("/models/{provider}")
    def provider_models(provider: str, search: Annotated[str, Query(max_length=256)] = "", actor: str = actor_dep):
        if not isinstance(harness.model, FallbackModel) or not harness.model.catalog:
            raise ValueError("This agent has no provider catalog.")
        return harness.model.catalog.models(provider, search)

    @app.post("/configuration/model")
    def select_model(body: dict[str, str], actor: str = actor_dep):
        if not isinstance(harness.model, FallbackModel):
            raise ValueError("This agent uses a fixed model adapter.")
        harness.model.select(body.get("model", ""))
        return configuration(actor)

    @app.put("/configuration/providers/{provider}/key")
    async def set_provider_key(provider: str, request: Request, actor: str = actor_dep):
        if actor != "local":
            raise HTTPException(403, "Provider setup requires the service operator.")
        if not isinstance(harness.model, FallbackModel) or harness.model.catalog is None:
            raise ValueError("This agent has no provider catalog.")
        # Never echo the submitted credential, even in request-validation errors.
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 16384:
                raise HTTPException(413, "Credential request is too large.")
            raw.extend(chunk)
        try:
            body = json.loads(raw)
        except (ValueError, RecursionError):
            raise HTTPException(422, "Invalid credential request.") from None
        if not isinstance(body, dict) or set(body) != {"key"}:
            raise HTTPException(422, "Supply a provider key.")
        await asyncio.to_thread(harness.model.catalog.set_key, provider, body["key"])
        return Response(status_code=200, content="{}", media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.get("/evaluations")
    def evaluations(actor: str = actor_dep):
        reports = []
        if harness.report_dir:
            for path in sorted(harness.report_dir.glob("*.json"), reverse=True)[:30]:
                if path.is_symlink() or path.stat().st_size > 1000000:
                    continue
                try:
                    report = json.loads(path.read_bytes())
                    reports.append({"name":path.stem,"model":report.get("model"),"cases":len(report["cases"]),
                                    "passed":sum(case["passed"] is True for case in report["cases"])})
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
        return reports

    @app.get("/memory")
    def memory(actor: str = actor_dep):
        return harness.store.notes(actor)

    @app.put("/memory/{label}")
    def save_note(label: str, body: dict[str, str], actor: str = actor_dep):
        harness.store.note(actor, label, body["value"] if "value" in body else "")
        return harness.store.notes(actor)

    @app.delete("/memory/{label}")
    def forget(label: str, actor: str = actor_dep):
        harness.store.note(actor, label, None)
        return harness.store.notes(actor)

    @app.get("/tools")
    def tools(actor: str = actor_dep):
        return harness.tools()

    @app.get("/skills")
    def skills(actor: str = actor_dep):
        return harness.list_skills()

    @app.post("/sessions")
    def start(body: StartRequest, actor: str = actor_dep):
        return harness.start(actor, body.timezone, body.command_id)

    @app.get("/sessions")
    def sessions(actor: str = actor_dep, archived: bool = False):
        return harness.sessions(actor, archived)

    @app.post("/sessions/{sid}/manage")
    def manage(sid: str, body: SessionControl, actor: str = actor_dep):
        return harness.manage(actor, sid, body.action, body.value, body.revision, body.command_id)

    @app.get("/sessions/{sid}")
    def session(sid: str, actor: str = actor_dep):
        return harness.get(actor, sid)

    @app.post("/sessions/{sid}/turns")
    def turn(sid: str, body: TurnRequest, actor: str = actor_dep):
        return harness.turn(actor, sid, body.text, body.revision, body.command_id)

    @app.post("/sessions/{sid}/decisions")
    def decide(sid: str, body: DecisionRequest, actor: str = actor_dep):
        return harness.decide(actor, sid, body.action, body.revision, body.command_id)

    @app.post("/sessions/{sid}/end")
    def end(sid: str, body: RevisionRequest, actor: str = actor_dep):
        return harness.end(actor, sid, body.revision, body.command_id)

    @app.post("/sessions/{sid}/compact")
    def compact(sid: str, body: RevisionRequest, actor: str = actor_dep):
        return harness.compact(actor, sid, body.revision, body.command_id)

    @app.get("/sessions/{sid}/artifacts/{key}")
    def artifact(sid: str, key: str, actor: str = actor_dep):
        name, encoded = harness.store.artifact(actor, sid, key)
        return Response(content=base64.b64decode(encoded),media_type="application/octet-stream",
                        headers={"Content-Disposition":f'attachment; filename="{name}"',"Cache-Control":"no-store"})

    @app.get("/sessions/{sid}/live")
    def live(sid: str, request: Request, after: Annotated[int, Query(ge=0)] = 0, actor: str = actor_dep):
        from voice_agent.presentation.api.live import live_stream
        return live_stream(harness, actor, sid, after, request)

    @app.get("/sessions/{sid}/events")
    def events(sid: str, after: Annotated[int, Query(ge=0)] = 0, actor: str = actor_dep):
        return harness.events(actor, sid, after)

    return app
