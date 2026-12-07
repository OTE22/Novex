"""Validate transport negotiation and route media into the selected voice provider."""
from voice_agent.application.ports.audio_transport import AudioTransport
from voice_agent.application.ports.realtime_provider import RealtimeProvider
from voice_agent.application.ports.stt_provider import STTProvider
from voice_agent.domain.value_objects.audio_frame import valid_rate


async def converse(transport: AudioTransport, hello, harness, actor, sid,
                   stt: STTProvider | None, native: RealtimeProvider | None):
    mode = hello.get("mode", "pipeline")
    rate = hello.get("rate")
    if mode == "native" and native and valid_rate(rate, native=True):
        await native.converse(transport, harness, actor, sid)
    elif mode == "pipeline" and stt and valid_rate(rate) and hello.get("language", "en") in {"en", "ar"}:
        await transport.send_json({"kind": "ready"})
        await stt.transcribe(transport, hello.get("language", "en"), rate)
    else:
        raise ValueError("Unsupported speech configuration.")
