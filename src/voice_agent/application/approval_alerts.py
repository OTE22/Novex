"""Tell an owner's registered devices once about each approval that keeps waiting."""
import asyncio
import logging
import time
from pathlib import PurePosixPath

from voice_agent.application.ports.notifier import Notifier


def pending_summary(state):
    """What a notification may show about a waiting approval: the tool and a file name, no arguments."""
    pending = state.get("pending") or {}
    path = (pending.get("arguments") or {}).get("path")
    name = PurePosixPath(str(path).replace("\\", "/")).name[:120] if isinstance(path, str) and path else ""
    return {"session": state["id"], "revision": state["revision"], "tool": str(pending.get("tool") or "")[:80],
            "file": name, "title": str(state.get("title") or "")[:120]}


class ApprovalAlerts:
    """Wake each of the owner's registered devices once per approval that is still waiting after ``delay``.

    It only reads session state and never decides anything: the device's page asks the service what is
    waiting and the person approves through the same decision endpoint as every other client. An approval
    answered within ``delay`` (for example at the keyboard) is never announced, and the database records
    each announced (session, revision), so a restart does not announce it again."""

    def __init__(self, store, notifier: Notifier, delay=20, clock=time.monotonic):
        self.store, self.notifier, self.delay, self.clock = store, notifier, delay, clock
        self.seen = {}

    def tick(self):
        """Announce approvals that became due; returns the (session, revision) pairs announced."""
        now = self.clock()
        waiting = {(state["id"], state["revision"]): owner for owner, state in self.store.awaiting_approvals()}
        self.seen = {key: self.seen.get(key, now) for key in waiting}
        announced = []
        for key, first in self.seen.items():
            if now - first < self.delay:
                continue
            owner = waiting[key]
            devices = self.store.coordination.subscriptions(owner)
            if not devices or not self.store.coordination.claim_alert(*key):
                continue
            for endpoint in devices:
                try:
                    if not self.notifier.wake(endpoint):
                        self.store.coordination.forget_endpoint(endpoint)
                except ValueError:
                    self.store.coordination.forget_endpoint(endpoint)
            announced.append(key)
        return announced

    async def run(self, stop, interval=2.0):
        while not stop.is_set():
            try:
                await asyncio.to_thread(self.tick)
            except Exception as exc:
                logging.getLogger(__name__).warning("Approval notifications failed (%s)", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), interval)
            except TimeoutError:
                pass
