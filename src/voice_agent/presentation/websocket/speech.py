"""Streaming speech adapters and an authenticated PCM transport for the browser."""
import asyncio
import json
import os
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from websockets.asyncio.client import connect

from voice_agent.domain import Missing


class DeepgramSpeech:
    """Streams mono PCM to STT and returns streaming PCM from the configured TTS voice."""

    def __init__(self, token, stt_model, tts_model):
        self.headers = {"Authorization": "Token " + token}
        self.stt_model = stt_model
        self.tts_model = tts_model

    async def transcribe(self, websocket, language, rate):
        params = urlencode({"model": self.stt_model, "language": language, "encoding": "linear16", "channels": 1,
                            "sample_rate": rate, "interim_results": "true", "endpointing": 300, "vad_events": "true"})
        async with connect("wss://api.deepgram.com/v1/listen?" + params, additional_headers=self.headers,
                           max_queue=8, open_timeout=10) as upstream:
            async def send_audio():
                while True:
                    data = await websocket.receive_bytes()
                    if not data or len(data) > 32000 or len(data) % 2:
                        raise ValueError("Invalid PCM frame.")
                    await upstream.send(data)

            async def send_text():
                final = []
                async for raw in upstream:
                    event = json.loads(raw)
                    if event["type"] == "SpeechStarted":
                        await websocket.send_json({"kind": "onset"})
                    elif event["type"] == "Results":
                        text = event["channel"]["alternatives"][0]["transcript"]
                        if event.get("is_final") and text:
                            final.append(text)
                        if event.get("speech_final"):
                            await websocket.send_json({"kind": "final", "text": " ".join(final)})
                            final.clear()
                        else:
                            partial = " ".join(final + ([] if event.get("is_final") else [text]))
                            await websocket.send_json({"kind": "partial", "text": partial})
                        if sum(map(len, final)) > 2000:
                            raise ValueError("Utterance exceeded the turn limit.")

            tasks = [asyncio.create_task(send_audio()), asyncio.create_task(send_text())]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def audio(self, text):
        params = {"model": self.tts_model, "encoding": "linear16", "sample_rate": 24000, "container": "none"}
        async with httpx.AsyncClient(timeout=20) as client:
            async with client.stream("POST", "https://api.deepgram.com/v1/speak", params=params, headers=self.headers,
                                     json={"text": text}) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(4096):
                    yield chunk


def install_speech(app, harness, authenticate, actor_dep):
    token = os.environ.get("DEEPGRAM_API_KEY")
    adapter = DeepgramSpeech(token, os.environ.get("VOICE_AGENT_STT_MODEL", "nova-3"),
                             os.environ.get("VOICE_AGENT_TTS_MODEL", "aura-2-thalia-en")) if token else None

    from voice_agent.infrastructure.realtime import RealtimeVoiceProvider
    native = None
    if os.environ.get("VOICE_AGENT_REALTIME_MODEL") and os.environ.get("VOICE_AGENT_REALTIME_KEY"):
        native = RealtimeVoiceProvider(os.environ["VOICE_AGENT_REALTIME_KEY"], os.environ["VOICE_AGENT_REALTIME_MODEL"])

    @app.get("/speech")
    def capability(actor: str = actor_dep):
        return {"streaming": adapter is not None, "native":native is not None}

    @app.websocket("/sessions/{sid}/speech")
    async def speech(websocket: WebSocket, sid: str):
        await websocket.accept()
        try:
            hello = await asyncio.wait_for(websocket.receive_json(), 5)
            actor = authenticate("Bearer " + str(hello.get("token", "")))
            harness.get(actor, sid)
            rate = hello.get("rate")
            lang = hello.get("language", "en")
            if hello.get("mode") == "native":
                if not native or rate != 24000:
                    await websocket.close(1008)
                    return
                await native.converse(websocket, harness, actor, sid)
                return
            if not adapter or rate not in {16000, 24000, 44100, 48000} or lang not in {"en", "ar"}:
                await websocket.close(1008)
                return
            await websocket.send_json({"kind": "ready"})
            await adapter.transcribe(websocket, lang, rate)
        except WebSocketDisconnect:
            pass
        except (HTTPException, Missing):
            await websocket.close(1008)
        except Exception:
            await websocket.close(1011)

    @app.get("/sessions/{sid}/audio/{seq}")
    async def answer_audio(sid: str, seq: int, actor: str = actor_dep):
        if not adapter:
            raise HTTPException(503, "Streaming speech is unconfigured.")
        events = harness.events(actor, sid, seq - 1)
        if not events or events[0]["sequence"] != seq or events[0]["kind"] not in {"answered", "speech_segment"}:
            raise HTTPException(404, "Answer not found.")
        text = events[0]["state"].get("fragment") or events[0]["state"]["message"]
        return StreamingResponse(adapter.audio(text[:1800]), media_type="application/octet-stream")
