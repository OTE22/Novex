"""Streaming speech recognition over Deepgram's WebSocket transport."""
import json
from urllib.parse import urlencode
from websockets.asyncio.client import connect

from voice_agent.application.voice.audio_pipeline import stream_pair
from voice_agent.application.voice.turn_manager import TurnManager
from voice_agent.domain.value_objects.audio_frame import pcm_frame
from voice_agent.infrastructure.audio.vad import speech_started


class DeepgramSTT:
    """Forwards PCM frames to the recognizer and returns endpointed transcript events."""

    def __init__(self, headers, model):
        self.headers = headers
        self.stt_model = model

    async def transcribe(self, websocket, language, rate):
        params = urlencode({"model": self.stt_model, "language": language, "encoding": "linear16", "channels": 1,
                            "sample_rate": rate, "interim_results": "true", "endpointing": 300, "vad_events": "true"})
        async with connect("wss://api.deepgram.com/v1/listen?" + params, additional_headers=self.headers,
                           max_queue=8, open_timeout=10) as upstream:
            async def send_audio():
                while True:
                    data = await websocket.receive_bytes()
                    await upstream.send(pcm_frame(data))

            async def send_text():
                turns = TurnManager()
                async for raw in upstream:
                    event = json.loads(raw)
                    if speech_started(event):
                        await websocket.send_json({"kind": "onset"})
                    elif event["type"] == "Results":
                        text = event["channel"]["alternatives"][0]["transcript"]
                        transcript = turns.accept(text, event.get("is_final"), event.get("speech_final"))
                        await websocket.send_json(transcript.message())

            await stream_pair(send_audio, send_text)
