"""Exact external action bound to a revision and an operator policy."""
from dataclasses import asdict, dataclass, field
from uuid import uuid4


@dataclass(frozen=True)
class ToolCall:
    """Captures the approved destination, arguments and policy for dispatch and replay."""

    tool: str
    arguments: dict
    identity: str
    policy: str
    id: str = field(default_factory=lambda: uuid4().hex)

    @classmethod
    def propose(cls, tool, arguments):
        return {**asdict(cls(tool.name, arguments, tool.identity, tool.policy)), "boundary": tool.boundary}
