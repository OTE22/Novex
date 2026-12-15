"""Approval notifications for signed-in devices: registration, the waiting-approval summary and the worker."""
from typing import Annotated

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from voice_agent.application.approval_alerts import ApprovalAlerts, pending_summary


class Subscription(BaseModel):
    model_config = ConfigDict(extra="ignore")
    endpoint: Annotated[str, Field(min_length=1, max_length=1024)]


class LazyPush:
    """Creates the Web Push signer, and with it its key file, only when a device first needs it."""

    def __init__(self, folder, subject):
        self.folder, self.subject, self.sender = folder, subject, None

    def get(self):
        if self.sender is None:
            from voice_agent.infrastructure.notifications.webpush import WebPush
            self.sender = WebPush(self.folder, self.subject)
        return self.sender

    def wake(self, endpoint):
        return self.get().wake(endpoint)


def install_notifications(app, harness, actor_dep, public, assets):
    """Add the notification routes; returns the ApprovalAlerts worker for the service lifespan."""
    from voice_agent.infrastructure.notifications.webpush import push_endpoint
    push = LazyPush(harness.push_folder, public or "mailto:novex@localhost")
    coordination = harness.store.coordination

    def writer(request):
        # Notifications belong to the person who decides, never to the read-only viewer.
        if request.state.readonly:
            raise HTTPException(403, "Read-only access.")

    @app.get("/notifications/key")
    def notification_key(request: Request, actor: str = actor_dep):
        writer(request)
        return {"key": push.get().public_key, "devices": len(coordination.subscriptions(actor)),
                "delay": harness.push_delay}

    @app.put("/notifications/subscription")
    def notification_subscribe(body: Subscription, request: Request, actor: str = actor_dep):
        writer(request)
        coordination.subscribe(actor, push_endpoint(body.endpoint))
        return {"devices": len(coordination.subscriptions(actor))}

    @app.delete("/notifications/subscription")
    def notification_unsubscribe(body: Subscription, request: Request, actor: str = actor_dep):
        writer(request)
        coordination.unsubscribe(actor, body.endpoint)
        return {"devices": len(coordination.subscriptions(actor))}

    @app.post("/notifications/test")
    def notification_test(request: Request, actor: str = actor_dep):
        writer(request)
        sent = 0
        for endpoint in coordination.subscriptions(actor):
            if push.wake(endpoint):
                sent += 1
            else:
                coordination.forget_endpoint(endpoint)
        return {"sent": sent}

    @app.get("/notifications/pending")
    def notification_pending(request: Request, actor: str = actor_dep):
        """What waits for this owner's approval: tool, file name and revision; never the arguments."""
        writer(request)
        return {"pending": [pending_summary(state) for _, state in harness.store.awaiting_approvals(actor)]}

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():
        # Served from the root so the worker's scope covers the whole page.
        return FileResponse(assets / "dashboard/sw.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-cache"})

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest():
        return FileResponse(assets / "dashboard/manifest.webmanifest", media_type="application/manifest+json")

    return ApprovalAlerts(harness.store, push, delay=harness.push_delay)
