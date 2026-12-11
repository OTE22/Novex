"""Streaming speech adapters and an authenticated PCM transport for the browser."""
import asyncio
import os

from fastapi import HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

from voice_agent.application.harness.remote import RemoteHarness
from voice_agent.domain import Missing
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from voice_agent.infrastructure.webrtc.peer import PeerService


from voice_agent.application.voice.session_orchestrator import converse
from voice_agent.application.voice.speech_output import answer_audio as synthesize
from voice_agent.infrastructure.audio.echo_cancellation import microphone_constraints
from voice_agent.infrastructure.audio.resampler import capture_rates
from voice_agent.infrastructure.stt.deepgram import DeepgramSTT
from voice_agent.infrastructure.tts.deepgram import DeepgramTTS


class DeepgramSpeech:
    """Supplies the paired recognition and synthesis interfaces for a single account."""

    def __init__(self, token, stt_model, tts_model):
        headers = {"Authorization": "Token " + token}
        self.transcribe = DeepgramSTT(headers, stt_model).transcribe
        self.audio = DeepgramTTS(headers, tts_model).audio


class PeerOffer(BaseModel):
    """Carries an authenticated browser SDP offer and PCM capture settings."""

    model_config = ConfigDict(extra="forbid")
    sdp: str = Field(min_length=1, max_length=32768)
    mode: Literal["pipeline", "native"]
    rate: Literal[16000, 24000, 44100, 48000]
    language: Literal["en", "ar"] = "en"


def install_speech(app, harness, authenticate, actor_dep, socket_actor=None):
    token = os.environ.get("DEEPGRAM_API_KEY")
    adapter = DeepgramSpeech(token, os.environ.get("VOICE_AGENT_STT_MODEL", "nova-3"),
                             os.environ.get("VOICE_AGENT_TTS_MODEL", "aura-2-thalia-en")) if token else None

    from voice_agent.infrastructure.realtime import RealtimeVoiceProvider
    native = None
    if os.environ.get("VOICE_AGENT_REALTIME_MODEL") and os.environ.get("VOICE_AGENT_REALTIME_KEY"):
        native = RealtimeVoiceProvider(os.environ["VOICE_AGENT_REALTIME_KEY"], os.environ["VOICE_AGENT_REALTIME_MODEL"])

    def view(scope):
        # A connection that arrived through the public address starts remote turns.
        return RemoteHarness(harness) if scope.get("state", {}).get("remote") else harness

    peers = None
    if os.environ.get("VOICE_AGENT_WEBRTC") == "1":
        import aiortc  # Verify the optional dependency at startup.
        peers = PeerService()

    @app.post("/sessions/{sid}/speech/offer")
    async def offer(sid: str, body: PeerOffer, request: Request, actor: str = actor_dep):
        if not peers:
            raise HTTPException(503, "WebRTC is disabled.")
        state = await asyncio.to_thread(harness.get, actor, sid)
        if state["status"] == "ended":
            raise HTTPException(409, "Session has ended.")
        if body.mode == "native" and (not native or body.rate != 24000) or body.mode == "pipeline" and not adapter:
            raise HTTPException(422, "Unsupported speech configuration.")
        async def run(transport):
            await converse(transport, body.model_dump(), view(request.scope), actor, sid, adapter, native)
        try:
            return await peers.answer(body.sdp, run)
        except (ValueError, AssertionError, TimeoutError) as exc:
            raise HTTPException(422, "Invalid or expired SDP offer.") from exc

    @app.get("/speech")
    def capability(actor: str = actor_dep):
        return {"streaming": adapter is not None, "native": native is not None, "microphone": microphone_constraints(), "capture_rates": capture_rates(), "webrtc": peers is not None}

    @app.websocket("/sessions/{sid}/speech")
    async def speech(websocket: WebSocket, sid: str):
        await websocket.accept()
        try:
            hello = await asyncio.wait_for(websocket.receive_json(), 5)
            token = str(hello.get("token") or "")
            actor = authenticate("Bearer " + token) if token or not socket_actor else socket_actor(websocket)
            state = await asyncio.to_thread(harness.get, actor, sid)
            if state["status"] == "ended":
                raise ValueError("Session has ended.")
            await converse(websocket, hello, view(websocket.scope), actor, sid, adapter, native)
        except WebSocketDisconnect:
            pass
        except (HTTPException, Missing, ValueError):
            await websocket.close(1008)
        except Exception:
            await websocket.close(1011)

    @app.get("/sessions/{sid}/audio/{seq}")
    async def answer_audio(sid: str, seq: int, actor: str = actor_dep):
        if not adapter:
            raise HTTPException(503, "Streaming speech is unconfigured.")
        events = await asyncio.to_thread(harness.events, actor, sid, seq - 1)
        return StreamingResponse(synthesize(adapter, events, seq), media_type="application/octet-stream")

    return peers
