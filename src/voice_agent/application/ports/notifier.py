from typing import Protocol


class Notifier(Protocol):
    """Wakes one registered device. Sends no content; returns False when the address is gone for good."""

    def wake(self, endpoint: str) -> bool: ...
