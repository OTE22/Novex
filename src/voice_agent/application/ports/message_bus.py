"""Command acceptance contract used by all session-changing interfaces."""
from collections.abc import Callable
from typing import Protocol


class MessageBus(Protocol):
    """Atomically applies an owner-scoped command and returns its durable retry receipt.

    ``artifacts`` are (id, name, base64) files stored with the command, such as images attached to a turn."""

    def command(self, owner: str, session_id: str | None, key: str, request: list,
                transition: Callable[..., tuple], *, learning_scope: str | None = None,
                artifacts: tuple | list = ()) -> dict: ...
