from typing import Protocol

from voice_agent.application.harness.tool_registry import Tool


class LanguageModel(Protocol):
    """Produces an assistant reply or one structured tool request per step."""

    def respond(self, messages: list[dict], tools: dict[str, Tool], on_text=None) -> dict: ...
