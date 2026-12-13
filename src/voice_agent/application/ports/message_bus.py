"""Command acceptance contract used by all session-changing interfaces."""
from collections.abc import Callable
from typing import Protocol


class MessageBus(Protocol):
    """Atomically applies an owner-scoped command and returns its durable retry receipt."""

    def command(self, owner: str, session_id: str | None, key: str, request: list,
                transition: Callable[..., tuple], *, learning_scope: str | None = None) -> dict: ...
