from typing import Protocol


class AudioTransport(Protocol):
    """Exchanges bounded microphone PCM and transcript or playback events with a client."""

    async def receive_bytes(self) -> bytes: ...
    async def send_json(self, message: dict) -> None: ...
