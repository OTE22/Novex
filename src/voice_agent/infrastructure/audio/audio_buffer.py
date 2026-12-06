"""Bound the queue of PCM messages waiting for upstream capacity."""
import asyncio

from voice_agent.domain.value_objects.audio_frame import pcm_frame


class AudioBuffer:
    """Queues complete PCM frames and signals overload before audio silently drifts."""

    def __init__(self):
        self.frames = asyncio.Queue(maxsize=8)

    def push(self, frame):
        self.frames.put_nowait(pcm_frame(frame))

    async def receive_bytes(self):
        return await self.frames.get()
