"""Operator-only sharing controls. Model output and linked channels cannot invoke them."""
from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field


class SharingChange(BaseModel):
    """Bind a device preference change to the displayed collector and preference revision."""
    model_config = ConfigDict(extra="forbid", strict=True)
    destination: str
    revision: int = Field(ge=0)
    enabled: bool


def install_feedback(app, store, authorize):
    def local(request: Request, response: Response, actor=Depends(authorize)):
        if (actor != "local" or request.state.readonly or getattr(request.state, "remote", False)
                or not request.client or request.client.host not in {"127.0.0.1", "::1", "testclient"}):
            raise HTTPException(403, "Manage sharing from the local operator's device.")
        response.headers["Cache-Control"] = "no-store"
        return store.feedback

    def configured(client=Depends(local)):
        if not client:
            raise HTTPException(409, "No feedback destination configured on this device.")
        return client

    @app.get("/feedback/sharing")
    def status(client=Depends(local)):
        return client.status() if client else {"destination": None, "enabled": False, "queued": 0}

    @app.put("/feedback/sharing")
    def change(body: SharingChange, client=Depends(configured)):
        return client.set_enabled(body.enabled, body.revision, body.destination)

    @app.get("/feedback/preview/{sid}")
    def preview(sid: str, client=Depends(configured)):
        return client.review(sid)

    @app.post("/feedback/share/{sid}")
    def share(sid: str, body: dict[str, str], client=Depends(configured)):
        return client.review(sid, body.get("confirmation", ""))
