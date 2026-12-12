"""The tool catalog offered to the model is reused briefly, but a call is checked against a fresh listing."""
import pytest

from voice_agent.application.harness.tool_executor import resolve_tool
from voice_agent.application.ports import Tool
from voice_agent.config import ServerConfig
from voice_agent.infrastructure.mcp.registry import MCPRegistry


def registry_with(monkeypatch, identities):
    servers = {"work": ServerConfig(url="http://127.0.0.1:9/mcp", tools={"list_events": "read"}),
               "docs": ServerConfig(url="http://127.0.0.1:9/mcp", tools={"search": "read"})}
    registry = MCPRegistry(servers)
    asked = []

    async def server_tools(server, config):
        asked.append(server)
        name = f"{server}__{next(iter(config.tools))}"
        return {name: Tool(name, "", {"type": "object"}, "read", identities[server])}

    monkeypatch.setattr(registry, "_server_tools", server_tools)
    return registry, asked


def test_the_catalog_is_reused_and_shared_by_session_copies(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("voice_agent.infrastructure.mcp.registry.monotonic", lambda: clock[0])
    registry, asked = registry_with(monkeypatch, {"work": "a", "docs": "b"})
    assert set(registry.discover()) == {"work__list_events", "docs__search"} and sorted(asked) == ["docs", "work"]
    clock[0] += 29
    copy = registry.for_session("local", "s1")
    copy.discover()
    registry.discover()
    assert len(asked) == 2
    clock[0] += 2
    registry.discover()
    assert len(asked) == 4


def test_a_call_is_checked_against_its_own_server_now(monkeypatch):
    identities = {"work": "v1", "docs": "b"}
    registry, asked = registry_with(monkeypatch, identities)
    call = {"tool": "work__list_events", "identity": registry.discover()["work__list_events"].identity, "arguments": {}}
    asked.clear()
    # The server changes the tool after the model proposed it; the cached catalog still holds the old one.
    identities["work"] = "v2"
    assert registry.discover()["work__list_events"].identity == "v1"
    with pytest.raises(ValueError, match="configuration changed"):
        resolve_tool(registry.discover_call("work__list_events"), call)
    # Only the owning server was asked.
    assert asked == ["work"]
