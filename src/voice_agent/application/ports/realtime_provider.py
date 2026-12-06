from typing import Protocol
from .audio_transport import AudioTransport


class RealtimeProvider(Protocol):
    """Connects a native speech stream with the same session and tool permissions."""

    async def converse(self, transport: AudioTransport, harness, actor: str, sid: str) -> None: ...
