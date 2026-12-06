"""Compatibility entry point for existing callers."""
from voice_agent.infrastructure.llm.chat import ChatModel, FallbackModel

__all__ = ['ChatModel', 'FallbackModel']
