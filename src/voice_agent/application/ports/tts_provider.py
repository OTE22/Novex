from collections.abc import AsyncIterator
from typing import Protocol


class TTSProvider(Protocol):
    """Yields little-endian 24 kHz PCM chunks for assistant speech."""

    def audio(self, text: str) -> AsyncIterator[bytes]: ...
