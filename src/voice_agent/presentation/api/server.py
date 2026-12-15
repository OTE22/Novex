"""Authenticated HTTP interface and local dispatch-worker lifecycle."""
import asyncio
import base64
import hashlib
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

from voice_agent.domain.entities.conversation_turn import MAX_TURN_CHARACTERS
from voice_agent.domain import Conflict, Missing
from urllib.parse import urlsplit
from voice_agent.config import public_origin
from voice_agent.presentation.api.edge import EdgeGuard
from voice_agent.presentation.api.browser_auth import COOKIE, LINK_SECONDS, SESSION_ID, SESSION_SECONDS, BrowserSessions, same_origin
from voice_agent.infrastructure.llm.chat import FallbackModel
from voice_agent.infrastructure.workers.dispatch import dispatch_jobs
from voice_agent.infrastructure.workers.lease import dispatcher_lease


class StartRequest(BaseModel):
    """Specifies the session timezone and a retry-safe client command ID."""

    model_config = ConfigDict(extra="forbid")
    timezone: str = Field(min_length=1, max_length=128)
    command_id: str = Field(min_length=1, max_length=128)


class AttachedImage(BaseModel):
    """One picture attached to a message: PNG, JPEG or WebP, base64-encoded, at most 2 MiB."""

    model_config = ConfigDict(extra="forbid")
    media_type: Literal["image/png", "image/jpeg", "image/webp"]
    data: str = Field(min_length=4, max_length=2 * 1024 * 1024 * 4 // 3 + 4)


class TurnRequest(BaseModel):
    """Carries a text instruction, and optionally up to four images, bound to the revision the caller observed."""

    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=MAX_TURN_CHARACTERS)
    images: list[AttachedImage] | None = Field(default=None, max_length=4)
    revision: int = Field(ge=0)
    command_id: str = Field(min_length=1, max_length=128)


class RewindRequest(BaseModel):
    """Names the request to rewind file edits from, the observed revision and a retry-safe command ID."""

    model_config = ConfigDict(extra="forbid")
    turn: int = Field(ge=1)
    revision: int = Field(ge=0)
    command_id: str = Field(min_length=1, max_length=128)


class RevisionRequest(BaseModel):
    """Names the observed session revision and retry-safe command identifier."""

    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    command_id: str = Field(min_length=1, max_length=128)


class DecisionRequest(RevisionRequest):
    """Approves, skips (declines only this action) or cancels the exact revision displayed to the caller."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["approve", "skip", "cancel", "reconcile"]


class SessionControl(RevisionRequest):
    """Binds an explicit session-management action to its observed revision and retry key."""

    action: Literal["rename", "archive", "unarchive", "fork", "delete", "permissions", "plan", "goal", "mode", "budget",
                    "routing"]
    value: str = Field(default="", max_length=2000)



def strong_token(token):
    """A token fit for internet exposure: 32+ ASCII characters, not a short repeated pattern."""
    return token.isascii() and len(token) >= 32 and len(set(token)) >= 12


def create_app(harness, credentials, *, worker=True, public_url=None, restrict_hosts=False, regional=None):
    """Build an API for a fixed mapping of authenticated actor names to bearer tokens.

    public_url is the operator's HTTPS origin (VOICE_AGENT_PUBLIC_URL). With restrict_hosts, only loopback
    names and that origin's host are served; requests through it are remote."""
    if regional and (credentials or harness.channels or not harness.store.command_limits):
        raise ValueError("Regional services require an isolated workspace without local credentials.")
    if (not credentials and not regional) or len(set(credentials.values())) != len(credentials):
        raise ValueError("Configure distinct credentials for each actor.")
    if any(not token.isascii() or len(token) < 24 for token in credentials.values()):
        raise ValueError("Use an ASCII token of at least 24 characters per actor.")
    public = public_origin(public_url)
    viewer = None if regional else os.environ.get("VOICE_AGENT_VIEWER_TOKEN")
    if public and any(not strong_token(token) for token in [*credentials.values(), *([viewer] if viewer else [])]):
        # Over the internet a token is the only barrier, so a short or repetitive one is refused at startup.
        raise ValueError("VOICE_AGENT_PUBLIC_URL makes the service reachable from the internet. Use random tokens of "
                         "at least 32 characters: python -c \"import secrets; print(secrets.token_urlsafe(32))\"")

    @asynccontextmanager
    async def lifespan(app):
        # A worker pool replaces the single dispatcher lease with per-session fenced claims.
        pooled = bool(regional) or harness.store.fenced
        with (dispatcher_lease(harness.store.path) if worker and not pooled else nullcontext()) as check_lease:
            if worker and not pooled:
                harness.store.recover()
            if harness.exporter:
                harness.exporter.thread.start()
            stop = asyncio.Event()
            delivery = asyncio.create_task(harness.channels.deliver(stop)) if harness.channels and worker else None
            slots = regional.policy.slots if regional else getattr(harness, "worker_slots", 4)
            background = asyncio.create_task(dispatch_jobs(harness, stop, check_lease, slots=slots,
                                                            distributed=pooled)) if worker else None
            app.state.dispatch = background
            app.state.delivery = delivery
            feedback = harness.store.feedback
            uploader = asyncio.create_task(feedback.run(stop)) if feedback and worker and not regional else None
            alerting = asyncio.create_task(alerts.run(stop)) if alerts and worker and not pooled else None
            app.state.draining = False
            try:
                yield
            finally:
                # Readiness fails first, so a load balancer stops sending work while running steps finish.
                app.state.draining = True
                stop.set()
                if peers:
                    await peers.close()
                tasks = [task for task in (delivery, background, uploader, alerting) if task is not None]
                try:
                    if tasks:
                        await asyncio.gather(*tasks, return_exceptions=True)
                finally:
                    if harness.redis:
                        await harness.redis.aclose()
                    if getattr(harness, "mcp_stdio", None):
                        await asyncio.to_thread(harness.mcp_stdio.close)
                    if harness.exporter:
                        harness.exporter.stop.set()
                        await asyncio.to_thread(harness.exporter.thread.join, 4)
                    harness.store.close()

    app = FastAPI(title=f"{harness.name} API", lifespan=lifespan)
    app.add_middleware(EdgeGuard, public_host=urlsplit(public).hostname if public else None, restrict_hosts=restrict_hosts)

    @app.get("/health/live", include_in_schema=False)
    def live_health():
        return {"status": "alive"}

    @app.get("/health/ready", include_in_schema=False)
    def ready_health():
        if getattr(app.state, "draining", False):
            raise HTTPException(503, "Shutting down.")
        dispatch = app.state.dispatch
        if dispatch is not None and dispatch.done():
            raise HTTPException(503, "Dispatcher unavailable.")
        delivery = app.state.delivery
        if delivery is not None and (delivery.done() or harness.channels.degraded):
            raise HTTPException(503, "Message delivery unavailable.")
        try:
            harness.store.ping()
            schema = harness.store.schema()
        except Exception as exc:
            raise HTTPException(503, "Storage unavailable.") from exc
        if schema["pending"]:
            raise HTTPException(503, "Database schema migrations are pending.")
        return {"status": "ready", "schema": schema["version"]}

    if harness.channels:
        harness.channels.install(app)

    def authenticate(authorization: Annotated[str | None, Header()] = None):
        scheme, _, supplied = (authorization or "").partition(" ")
        if scheme.lower() == "bearer" and supplied.isascii():
            for actor, token in credentials.items():
                if hmac.compare_digest(supplied, token):
                    return actor
        raise HTTPException(401, "Bearer credential required.", headers={"WWW-Authenticate": "Bearer"})

    if viewer and ("local" not in credentials or len(viewer) < 24 or not viewer.isascii() or viewer in credentials.values()):
        raise ValueError("Configure a distinct read-only token for the local service.")
    buckets = {}
    bucket_lock = Lock()
    browser = BrowserSessions(credentials, viewer)

    def from_cookie(request):
        """Resolve the browser session cookie; changes must come from the page's own origin."""
        checked = browser.verify(request.cookies.get(COOKIE))
        if not checked:
            raise HTTPException(401, "Sign in required.", headers={"WWW-Authenticate": "Bearer"})
        if request.method not in {"GET", "HEAD"} and not same_origin(request.headers, request.base_url):
            raise HTTPException(403, "Cross-origin request refused.")
        return checked[0], checked[1]

    def authorize(request: Request, authorization: Annotated[str | None, Header()] = None):
        supplied = (authorization or "").split(" ", 1)
        if regional:
            if not authorization and COOKIE in request.cookies:
                if request.method != "GET" and not same_origin(request.headers, request.base_url):
                    raise HTTPException(403, "Cross-origin request refused.")
                authorization = "Bearer " + request.cookies[COOKIE]
            actor, readonly = regional.authorize(request, authorization)
        elif authorization is None and COOKIE in request.cookies:
            actor, readonly = from_cookie(request)
        else:
            readonly = bool(viewer and len(supplied) == 2 and supplied[0].lower() == "bearer"
                            and supplied[1].isascii() and hmac.compare_digest(supplied[1], viewer))
            actor = "local" if readonly else authenticate(authorization)
        if readonly and request.method != "GET":
            raise HTTPException(403, "Read-only access.")
        # Thinking text is shown only to the session owner, never to the read-only viewer.
        request.state.readonly = readonly
        with bucket_lock:
            now = monotonic()
            remaining, then = buckets.get((actor, readonly), (240, now))
            remaining = min(240, remaining + (now - then) * 20)
            if remaining < 1:
                raise HTTPException(429, "Request rate exceeded.")
            buckets[(actor, readonly)] = (remaining - 1, now)
        return actor

    actor_dep = Depends(authorize)
    if regional:
        regional.install(app, authorize)
    else:
        from voice_agent.presentation.api.protocol_ws import install_protocol
        install_protocol(app, harness, credentials, viewer, browser)
        from voice_agent.presentation.api.feedback import install_feedback
        install_feedback(app, harness.store, authorize)
        Device = Annotated[str, Query(pattern=r"^[A-Za-z0-9_-]{1,40}$")]

        # Each client labels itself so a reconnect resumes from its own acknowledged journal position.
        @app.get("/sessions/{sid}/cursor")
        def local_cursor(sid: str, device: Device, actor: str = actor_dep):
            return {"sequence": harness.store.coordination.cursor(actor, device, sid)}

        @app.put("/sessions/{sid}/cursor")
        def local_acknowledge(sid: str, device: Device, sequence: Annotated[int, Query(ge=0)],
                              actor: str = actor_dep):
            return {"sequence": harness.store.coordination.cursor(actor, device, sid, sequence)}

    @app.get("/quality/consent")
    def quality_consent(actor: str = actor_dep):
        return harness.store.coordination.consent(actor)

    @app.put("/quality/consent")
    def update_quality_consent(enabled: bool, revision: Annotated[int, Query(ge=0)], actor: str = actor_dep):
        return harness.store.coordination.consent(actor, enabled, revision)

    if harness.channels and worker:
        @app.get("/deliveries/uncertain")
        def pending_deliveries(request: Request, actor: str = actor_dep):
            if actor != "local" or request.state.readonly or getattr(request.state, "remote", False):
                raise HTTPException(403, "Local operator required.")
            return harness.channels.reviewable()

        @app.post("/deliveries/{attempt}/resolve")
        def resolve_delivery(attempt: str, body: dict[str, str], request: Request, actor: str = actor_dep):
            if actor != "local" or getattr(request.state, "remote", False):
                raise HTTPException(403, "Local operator required.")
            harness.channels.reconcile(attempt, body.get("outcome"))
            return {"outcome": body["outcome"]}

    def signed_in(response, request, actor, readonly):
        response.set_cookie(COOKIE, browser.issue(actor, readonly), max_age=SESSION_SECONDS, path="/",
                            httponly=True, samesite="strict", secure=request.url.scheme == "https")
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/auth/login", include_in_schema=False)
    def browser_login(request: Request, body: dict):
        """Exchange a pasted token for a session cookie once; the page never keeps the token."""
        if not same_origin(request.headers, request.base_url):
            raise HTTPException(403, "Cross-origin request refused.")
        # EdgeGuard counts each 401 here against the client's address and answers 429 after ten.
        token = body.get("token")
        if regional:
            if not isinstance(token, str) or len(token) > 3800:
                raise HTTPException(401, "Invalid access token.")
            actor, readonly = regional.authorize(request, "Bearer " + token)
            response = JSONResponse({"actor": actor, "readonly": readonly}, headers={"Cache-Control": "no-store"})
            response.set_cookie(COOKIE, token, httponly=True, secure=True, samesite="strict", path="/", max_age=900)
            return response
        match = browser.match(token) if isinstance(token, str) else None
        if not match:
            raise HTTPException(401, "That token is not valid for this service.")
        return signed_in(JSONResponse({"actor": match[0], "readonly": match[1]}), request, *match)

    @app.get("/auth/session", include_in_schema=False)
    def browser_session(request: Request):
        """Report and renew the browser session, so an active browser stays signed in."""
        if regional:
            actor, readonly = regional.authorize(request, "Bearer " + request.cookies.get(COOKIE, ""))
            return JSONResponse({"actor": actor, "readonly": readonly}, headers={"Cache-Control": "no-store"})
        actor, readonly = from_cookie(request)
        return signed_in(JSONResponse({"actor": actor, "readonly": readonly}), request, actor, readonly)

    def confirm_page(code, session):
        from html import escape
        hidden = f'<input type="hidden" name="code" value="{escape(code)}">' + (
            f'<input type="hidden" name="session" value="{escape(session)}">' if session else "")
        return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
                "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
                "<meta name=\"robots\" content=\"noindex\"><title>Sign in to Novex</title><style>"
                "body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b1120;color:#e2e8f0;"
                "font:16px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}"
                "main{width:min(360px,88vw);padding:32px;border:1px solid #334155;border-radius:16px;background:#111a2e;"
                "text-align:center;box-shadow:0 20px 60px #0008}"
                "h1{margin:0 0 8px;font-size:22px}p{margin:0 0 24px;color:#94a3b8}"
                "button{width:100%;padding:14px;border:0;border-radius:10px;font:600 17px system-ui,sans-serif;"
                "color:#0b1120;background:linear-gradient(90deg,#38bdf8,#a78bfa);cursor:pointer}"
                "small{display:block;margin-top:16px;color:#64748b}</style></head><body><main>"
                "<h1>Sign in to Novex</h1><p>Sign this device in to your Novex workspace for 30 days.</p>"
                f"<form method=\"post\" action=\"/auth/open\">{hidden}<button type=\"submit\" autofocus>Sign in</button></form>"
                "<small>Only continue if you asked for this link. It works once, within five minutes.</small>"
                "</main></body></html>")

    @app.post("/auth/link")
    def browser_link(body: dict, request: Request, authorization: Annotated[str | None, Header()] = None):
        """Mint a five-minute, single-use sign-in link for a terminal holding the operator token."""
        actor = authenticate(authorization)
        session = body.get("session")
        if session is not None and not (isinstance(session, str) and SESSION_ID.fullmatch(session)):
            raise HTTPException(422, "Invalid session ID.")
        query = "code=" + browser.issue(actor, False, "link", LINK_SECONDS) + ("&session=" + session if session else "")
        return {"path": "/auth/open?" + query, "expires_in": LINK_SECONDS}

    def link_response(response):
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/auth/open", include_in_schema=False)
    def browser_open(request: Request, code: str = Query("", max_length=2048), session: str = Query("", max_length=64)):
        """Show a confirmation for a sign-in link without using it up.

        Phone camera apps, chat apps and browsers often load a link once to preview it. Only the button on
        this page redeems the code, so such a preview cannot spend it before the person opens it."""
        from fastapi.responses import HTMLResponse, RedirectResponse
        if not browser.usable(code):
            return link_response(RedirectResponse("/?signin=expired", status_code=303))
        session = session if session and SESSION_ID.fullmatch(session) else ""
        page = link_response(HTMLResponse(confirm_page(code, session)))
        # With no-referrer, browsers send the button's POST with Origin: null, which the origin check refuses.
        # The page loads nothing from elsewhere, so a same-origin referrer reaches only this service.
        page.headers["Referrer-Policy"] = "same-origin"
        return page

    @app.post("/auth/open", include_in_schema=False)
    async def browser_confirm(request: Request):
        """Redeem a confirmed sign-in link once and set the session cookie."""
        from urllib.parse import parse_qs
        from fastapi.responses import RedirectResponse
        if not same_origin(request.headers, request.base_url):
            raise HTTPException(403, "Cross-origin request refused.")
        body = await request.body()
        if len(body) > 4096:
            raise HTTPException(413, "Request is too large.")
        form = parse_qs(body.decode("latin-1"))
        code, session = (form.get("code") or [""])[0], (form.get("session") or [""])[0]
        match = browser.redeem(code)
        target = "/?session=" + session if session and SESSION_ID.fullmatch(session) else "/"
        if not match:
            return link_response(RedirectResponse("/?signin=expired", status_code=303))
        return link_response(signed_in(RedirectResponse(target, status_code=303), request, *match))

    @app.post("/auth/logout", include_in_schema=False)
    def browser_logout(request: Request):
        if not same_origin(request.headers, request.base_url):
            raise HTTPException(403, "Cross-origin request refused.")
        response = JSONResponse({"signed_out": True})
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict", secure=request.url.scheme == "https")
        return response

    assets = Path(__file__).resolve().parents[2] / "_frontend"
    if not assets.is_dir():
        assets = Path(__file__).resolve().parents[4] / "frontend"
    if not regional and getattr(harness, "case_runner", None):
        def operator(request, actor):
            # Saved cases hold the operator's requests and file copies, and running them uses the model.
            if actor != "local" or request.state.readonly or getattr(request.state, "remote", False):
                raise HTTPException(403, "Local operator required.")

        @app.get("/cases")
        def saved_cases(request: Request, actor: str = actor_dep):
            operator(request, actor)
            rows = harness.store.eval_cases(actor)
            return {"cases": [{"id": row["case"]["id"], "prompt": row["case"]["prompt"][:200],
                               "checks": {key: row["case"][key] for key in ("tools_include", "tools_exclude",
                                                                           "contains", "excludes", "status")
                                          if key in row["case"]},
                               "files": sorted(row["case"].get("files", {})), "result": row["result"]}
                              for row in rows], "run": harness.case_runner.status()}

        @app.post("/cases/run")
        def run_saved_cases(request: Request, actor: str = actor_dep):
            operator(request, actor)
            return harness.case_runner.start(actor)

        @app.delete("/cases/{case_id}")
        def remove_saved_case(case_id: str, request: Request, actor: str = actor_dep):
            operator(request, actor)
            if not harness.store.remove_case(actor, case_id):
                raise HTTPException(404, "No saved case with that ID.")
            return {"removed": case_id}

    alerts = None
    if not regional and getattr(harness, "push_folder", None):
        from voice_agent.presentation.api.notifications import install_notifications
        alerts = install_notifications(app, harness, actor_dep, public, assets)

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
        # Versioned script and style URLs: a rebuilt bundle is fetched at once instead of a cached older copy.
        for name in ("app.js", "app.css"):
            try:
                version = hashlib.sha256((assets / "dashboard" / name).read_bytes()).hexdigest()[:12]
            except OSError:
                continue
            template = template.replace(f'"/assets/dashboard/{name}"', f'"/assets/dashboard/{name}?v={version}"')
        return HTMLResponse(template.replace("{{agent_name}}", escape(harness.name)),
                            headers={"Cache-Control": "no-cache"})

    app.mount("/assets", StaticFiles(directory=assets), name="assets")


    @app.exception_handler(ValueError)
    async def invalid(request: Request, exc: ValueError):
        return JSONResponse({"detail": str(exc)}, status_code=409 if isinstance(exc, Conflict) else 422)

    @app.exception_handler(Missing)
    async def missing(request: Request, exc: Missing):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    from voice_agent.presentation.websocket.speech import install_speech
    def socket_actor(websocket):
        """Accept a browser cookie on the speech socket only from the page's own origin, never read-only."""
        checked = browser.verify(websocket.cookies.get(COOKIE))
        page = str(websocket.base_url).replace("ws", "http", 1)
        if not checked or checked[1] or not same_origin(websocket.headers, page):
            raise HTTPException(401, "Sign in required.")
        return checked[0]

    if regional:
        peers = None

        @app.get("/speech")
        def regional_speech(actor: str = actor_dep):
            return {}
    else:
        peers = install_speech(app, harness, authenticate, actor_dep, socket_actor)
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
        facts = {}
        if settings.get("model"):
            facts["model_info"] = harness.model.info(settings["model"]) or {}
        return {"name": harness.name, **harness.profile, **settings, **facts,
                "context_characters": harness.context_characters, "budget": harness.budget}

    @app.get("/configuration/account")
    def account(actor: str = actor_dep):
        if actor != "local":
            raise HTTPException(403, "Account details require the service operator.")
        if not isinstance(harness.model, FallbackModel) or harness.model.catalog is None:
            return {}
        from voice_agent.infrastructure.llm.accounts import provider_accounts
        return provider_accounts(harness.model)

    @app.get("/models")
    def model_providers(actor: str = actor_dep):
        if regional:
            return []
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

    def mcp_setup(actor):
        if actor != "local":
            raise HTTPException(403, "MCP setup requires the service operator.")
        if regional or harness.store.fenced:
            raise ValueError("This service runs as several replicas. Change the profile file on each and restart them.")
        setup = getattr(harness, "mcp_setup", None)
        if setup is None:
            raise ValueError("This service has no profile file for MCP setup.")
        return setup

    async def private_body(request):
        """A small JSON object that may carry a token. Its content is never echoed, even in validation errors."""
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 65536:
                raise HTTPException(413, "Request is too large.")
            raw.extend(chunk)
        try:
            body = json.loads(raw or b"{}")
        except (ValueError, RecursionError):
            raise HTTPException(422, "Invalid request.") from None
        if not isinstance(body, dict):
            raise HTTPException(422, "Invalid request.")
        return body

    def text_field(body, key, required=False):
        value = body.get(key)
        if value is None and not required:
            return None
        if not isinstance(value, str) or not value or len(value) > 2048:
            raise HTTPException(422, f"Supply {key} as text.")
        return value

    @app.get("/configuration/mcp")
    def mcp_servers(actor: str = actor_dep):
        return mcp_setup(actor).servers()

    @app.post("/configuration/mcp/probe")
    async def mcp_probe(request: Request, actor: str = actor_dep):
        setup = mcp_setup(actor)
        body = await private_body(request)
        if set(body) - {"url", "token", "token_env", "name"}:
            raise HTTPException(422, "Unknown field.")
        args = {key: text_field(body, key) for key in ("url", "token", "token_env", "name")}
        if args["url"] is None and args["name"] is None:
            raise HTTPException(422, "Supply a URL or a configured server name.")
        tools = await asyncio.to_thread(setup.probe, **args)
        return Response(json.dumps(tools), media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.put("/configuration/mcp/{name}")
    async def mcp_save(name: str, request: Request, actor: str = actor_dep):
        setup = mcp_setup(actor)
        body = await private_body(request)
        if set(body) - {"url", "token", "token_env", "tools", "auto_mode"}:
            raise HTTPException(422, "Unknown field.")
        tools, auto = body.get("tools"), body.get("auto_mode") or []
        if (not isinstance(tools, dict) or len(tools) > 256
                or any(not isinstance(k, str) or v not in ("read", "confirm") for k, v in tools.items())):
            raise HTTPException(422, "Supply tools as a map of tool name to read or confirm.")
        if not isinstance(auto, list) or any(not isinstance(item, str) for item in auto):
            raise HTTPException(422, "Supply auto_mode as a list of tool names.")
        row = await asyncio.to_thread(setup.save, name, text_field(body, "url", True), tools,
                                      text_field(body, "token"), text_field(body, "token_env"), auto)
        return Response(json.dumps(row), media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.delete("/configuration/mcp/{name}")
    def mcp_remove(name: str, actor: str = actor_dep):
        mcp_setup(actor).remove(name)
        return {"removed": name}

    @app.post("/configuration/mcp/{name}/test")
    async def mcp_test(name: str, actor: str = actor_dep):
        return await asyncio.to_thread(mcp_setup(actor).test, name)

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
    def tools(actor: str = actor_dep, session: str | None = None):
        return harness.tools(actor, session)

    @app.get("/skills")
    def skills(actor: str = actor_dep, session: str | None = None, detail: bool = False):
        # With a session, the skills that chat sees: its project's .novex/skills and settings included.
        if detail:
            return harness.skill_listing(actor, session)
        return harness.list_skills(actor, session) if session else harness.list_skills()

    @app.post("/sessions")
    def start(body: StartRequest, request: Request, actor: str = actor_dep):
        return harness.start(actor, body.timezone, body.command_id, remote=bool(getattr(request.state, "remote", False)))

    @app.get("/sessions")
    def sessions(actor: str = actor_dep, archived: bool = False):
        return harness.sessions(actor, archived)

    @app.post("/sessions/{sid}/manage")
    def manage(sid: str, body: SessionControl, actor: str = actor_dep):
        if regional and body.action in {"budget", "permissions", "mode"}:
            raise HTTPException(403, "Workspace policy is managed by the operator.")
        return harness.manage(actor, sid, body.action, body.value, body.revision, body.command_id)

    @app.get("/sessions/{sid}/memory")
    def session_memory(sid: str, actor: str = actor_dep):
        return harness.memory(actor, sid)

    @app.get("/sessions/{sid}")
    def session(sid: str, actor: str = actor_dep):
        return harness.get(actor, sid)

    @app.post("/sessions/{sid}/turns")
    def turn(sid: str, body: TurnRequest, request: Request, actor: str = actor_dep):
        if actor != "local" and harness.share_request(body.text) is not None:
            raise HTTPException(403, "Only the local operator may share service files.")
        images = [image.model_dump() for image in body.images] if body.images else None
        return harness.submit(actor, sid, body.text, body.revision, body.command_id,
                              remote=bool(getattr(request.state, "remote", False)), account_rating=bool(regional),
                              images=images)

    @app.post("/sessions/{sid}/decisions")
    def decide(sid: str, body: DecisionRequest, actor: str = actor_dep):
        return harness.decide(actor, sid, body.action, body.revision, body.command_id)

    @app.post("/sessions/{sid}/end")
    def end(sid: str, body: RevisionRequest, actor: str = actor_dep):
        return harness.end(actor, sid, body.revision, body.command_id)

    @app.post("/sessions/{sid}/compact")
    def compact(sid: str, body: RevisionRequest, actor: str = actor_dep):
        return harness.compact(actor, sid, body.revision, body.command_id)

    @app.get("/sessions/{sid}/checkpoints")
    def checkpoints(sid: str, actor: str = actor_dep):
        return harness.checkpoint_turns(actor, sid)

    @app.post("/sessions/{sid}/rewind")
    def rewind(sid: str, body: RewindRequest, actor: str = actor_dep):
        return harness.rewind(actor, sid, body.turn, body.revision, body.command_id)

    @app.get("/sessions/{sid}/artifacts/{key}")
    def artifact(sid: str, key: str, actor: str = actor_dep):
        name, encoded = harness.store.artifact(actor, sid, key)
        # Screenshots keep their image type so the workspace can preview them; everything else downloads.
        kind = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}.get(
            name.rsplit(".", 1)[-1].lower(), "application/octet-stream")
        return Response(content=base64.b64decode(encoded),media_type=kind,
                        headers={"Content-Disposition":f'attachment; filename="{name}"',"Cache-Control":"no-store"})

    @app.get("/sessions/{sid}/live")
    def live(sid: str, request: Request, after: Annotated[int, Query(ge=0)] = 0, actor: str = actor_dep):
        from voice_agent.presentation.api.live import live_stream
        return live_stream(harness, actor, sid, after, request, include_thinking=not request.state.readonly)

    @app.get("/sessions/{sid}/progress")
    def progress(sid: str, request: Request, actor: str = actor_dep):
        harness.get(actor, sid)
        return harness.live.get(actor, sid, include_thinking=not request.state.readonly)

    @app.get("/sessions/{sid}/events")
    def events(sid: str, after: Annotated[int, Query(ge=0)] = 0, actor: str = actor_dep):
        return harness.events(actor, sid, after)

    return app
