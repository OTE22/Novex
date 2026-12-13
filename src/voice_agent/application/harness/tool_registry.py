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
    boundary: str = "external"


class ToolRegistry(Protocol):
    """Discovers configured tools and invokes them at their external server."""

    def discover(self) -> dict[str, Tool]: ...

    def invoke(self, tool: Tool, arguments: dict) -> Any: ...
