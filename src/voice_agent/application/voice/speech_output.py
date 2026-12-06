from voice_agent.application.ports.tts_provider import TTSProvider
from voice_agent.domain import Missing


def answer_audio(provider: TTSProvider, rows, sequence):
    if not rows or rows[0]["sequence"] != sequence or rows[0]["kind"] not in {"answered", "speech_segment"}:
        raise Missing("Answer not found.")
    state = rows[0]["state"]
    return provider.audio((state.get("fragment") or state["message"])[:1800])
