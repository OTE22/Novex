"""Map provider speech onset events to local playback interruption."""


def speech_started(event):
    return event.get("type") in {"SpeechStarted", "input_audio_buffer.speech_started"}
