"""Streaming synthesis over the Deepgram HTTP API."""
import httpx


class DeepgramTTS:
    """Streams mono 24 kHz PCM for a configured provider voice."""

    def __init__(self, headers, model):
        self.headers = headers
        self.tts_model = model

    async def audio(self, text):
        params = {"model": self.tts_model, "encoding": "linear16", "sample_rate": 24000, "container": "none"}
        async with httpx.AsyncClient(timeout=20) as client:
            async with client.stream("POST", "https://api.deepgram.com/v1/speak", params=params, headers=self.headers,
                                     json={"text": text}) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(4096):
                    yield chunk
