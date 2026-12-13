"""Optional standalone feedback collector. No access to developers' Novex service credentials."""
from contextlib import asynccontextmanager
import asyncio
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
from time import time
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from voice_agent.infrastructure.persistence.storage import connection


class Contribution(BaseModel):
    """Accept only a rating, model label, coarse verification signals and an optional reviewed answer."""
    model_config = ConfigDict(extra="forbid", strict=True)
    rating: Literal["bad", "fine", "good"]
    reason: Literal["other", "verify", "accuracy", "execution", "tools", "instructions", "speed", "tokens", "permissions"]
    model: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/+-]{0,127}$")
    verified: bool
    tool_failed: bool
    response: str | None = Field(default=None, min_length=1, max_length=4000)


def fingerprint(token):
    return sha256(token.encode()).hexdigest()


def create_collector(path, device_hashes, reviewer_hash, days=30):
    """Use distinct upload-only installation keys and one read-only reviewer credential."""
    import re
    if (not device_hashes or reviewer_hash in device_hashes or not 1 <= days <= 365 or
            not all(re.fullmatch("[a-f0-9]{64}", h) for h in [*device_hashes, reviewer_hash])):
        raise ValueError("Configure separate SHA-256 digests for installation and reviewer credentials.")
    with connection(path, write=True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS contributions (
            device TEXT, id TEXT, version INTEGER, payload TEXT, created BIGINT, PRIMARY KEY(device,id))""")
        db.execute("CREATE INDEX IF NOT EXISTS retention ON contributions(created)")

    def expire():
        with connection(path, write=True) as db:
            db.execute("UPDATE contributions SET payload=NULL,version=3 WHERE version<3 AND created<?",
                       (int(time()) - days * 86400,))

    @asynccontextmanager
    async def lifespan(app):
        stop = asyncio.Event()
        async def retention():
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), 3600)
                except TimeoutError:
                    await asyncio.to_thread(expire)
        await asyncio.to_thread(expire)
        task = asyncio.create_task(retention())
        app.state.retention = task
        try:
            yield
        finally:
            stop.set()
            await task

    app = FastAPI(title="Novex feedback", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def limit(request, call_next):
        if request.method == "PUT":
            length = request.headers.get("content-length", "")
            if not length.isdigit() or len(length) > 6 or int(length) > 65536 or "transfer-encoding" in request.headers:
                return Response(status_code=413)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, error):
        return JSONResponse({"detail": "Invalid contribution."}, status_code=422)

    def credential(authorization: Annotated[str | None, Header()] = None):
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or len(token) < 32:
            raise HTTPException(401, "Credential required.")
        return fingerprint(token)

    def device(key=Depends(credential)):
        if key not in device_hashes:
            raise HTTPException(403, "Unknown installation.")
        return key

    def reviewer(key=Depends(credential)):
        if not hmac.compare_digest(key, reviewer_hash):
            raise HTTPException(403, "Reviewer access required.")

    def save(source, entry, data):
        if not re.fullmatch(r"[a-f0-9]{32}", entry):
            raise HTTPException(422, "Invalid contribution ID.")
        version = 3 if data is None else 2 if "response" in data else 1
        payload = json.dumps(data, sort_keys=True) if data is not None else None
        with connection(path, write=True) as db:
            row = db.execute("SELECT * FROM contributions WHERE device=? AND id=?", (source, entry)).fetchone()
            if not row:
                db.execute("INSERT INTO contributions VALUES(?,?,?,?,?)", (source, entry, version, payload, int(time())))
            elif version > row["version"]:
                if version == 2 and json.loads(row["payload"]) != {k:v for k,v in data.items() if k != "response"}:
                    raise HTTPException(409, "Rating changed.")
                db.execute("UPDATE contributions SET version=?,payload=? WHERE device=? AND id=?",
                           (version, payload, source, entry))
            elif row["version"] == 3 and version < 3:
                raise HTTPException(410, "Contribution retired.")
            elif row["version"] == version and payload != row["payload"]:
                raise HTTPException(409, "Contribution changed.")
        return {"id": entry, "version": version}

    @app.get("/health/ready")
    def ready():
        if app.state.retention.done():
            raise HTTPException(503, "Retention unavailable.")
        with connection(path) as db:
            db.execute("SELECT 1 FROM contributions LIMIT 1")
        return {"status": "ready"}

    @app.put("/v1/feedback/{entry}")
    def submit(entry: str, body: Contribution, source=Depends(device)):
        return save(source, entry, body.model_dump(exclude_none=True))

    @app.delete("/v1/feedback/{entry}")
    def delete(entry: str, source=Depends(device)):
        return save(source, entry, None)

    @app.get("/v1/feedback", dependencies=[Depends(reviewer)])
    def review(limit: Annotated[int, Query(ge=1, le=100)] = 25,
               offset: Annotated[int, Query(ge=0, le=1000000)] = 0, responses_only: bool = False):
        with connection(path) as db:
            rows = db.execute("""SELECT id,created,payload FROM contributions WHERE version BETWEEN ? AND 2 AND created>=?
                                 ORDER BY created DESC,id,device LIMIT ? OFFSET ?""",
                              (2 if responses_only else 1, int(time()) - days * 86400, limit, offset))
            return [{"id": r["id"], "received_at": r["created"], **json.loads(r["payload"])} for r in rows]

    @app.get("/v1/summary", dependencies=[Depends(reviewer)])
    def summary():
        from collections import Counter
        counts = Counter()
        with connection(path) as db:
            for row in db.execute("SELECT payload FROM contributions WHERE version<3 AND created>=?",
                                  (int(time()) - days * 86400,)):
                data = json.loads(row["payload"])
                counts[data["model"], data["reason"], data["rating"]] += 1
        return [dict(model=k[0], reason=k[1], rating=k[2], count=n) for k,n in counts.most_common()]

    return app


def create_hub():
    """Read only collector-specific settings, never a developer's chat database or service token."""
    path = Path(os.environ["NOVEX_HUB_DATABASE"]).resolve()
    if path.name.lower() == "harness.sqlite3":
        raise ValueError("Use a separate collector database.")
    return create_collector(path, set(os.environ["NOVEX_HUB_DEVICE_HASHES"].split(",")),
                            os.environ["NOVEX_HUB_REVIEWER_HASH"], int(os.getenv("NOVEX_HUB_RETENTION_DAYS", "30")))
