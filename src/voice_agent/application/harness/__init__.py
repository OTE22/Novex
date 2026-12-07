"""Public interface to the headless agent."""
from .compaction import context_messages
from .tool_executor import validate_call


def __getattr__(name):
    if name == "AgentHarness":
        from .agent_loop import AgentHarness
        return AgentHarness
    raise AttributeError(name)


__all__ = ["AgentHarness", "context_messages", "validate_call"]
