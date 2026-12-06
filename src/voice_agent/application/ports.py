"""Interfaces for the harness's two external dependencies."""
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class Tool:
    """Binds an advertised schema to the operator's policy and external destination."""

    name: str
    description: str
    schema: dict
    policy: str
    identity: str


class ToolRegistry(Protocol):
    """Discovers configured tools and invokes them at their external server."""

    def discover(self) -> dict[str, Tool]: ...

    def invoke(self, tool: Tool, arguments: dict) -> Any: ...


class LanguageModel(Protocol):
    """Produces an assistant reply or one structured tool request per step."""

    def respond(self, messages: list[dict], tools: dict[str, Tool], on_text=None) -> dict: ...
