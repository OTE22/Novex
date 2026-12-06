from typing import Protocol
from .audio_transport import AudioTransport


class STTProvider(Protocol):
    """Streams microphone audio and produces partial, final and onset events."""

    async def transcribe(self, transport: AudioTransport, language: str, rate: int) -> None: ...
