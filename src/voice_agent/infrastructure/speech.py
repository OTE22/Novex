"""Compatibility entry point for existing callers."""
from voice_agent.presentation.websocket.speech import DeepgramSpeech, install_speech

__all__ = ['DeepgramSpeech', 'install_speech']
