from typing import Protocol


class MemoryStore(Protocol):
    """Reads the authenticated owner's durable preferences for model context."""

    def notes(self, owner: str) -> dict[str, str]: ...
