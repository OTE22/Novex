"""Exercise the everyday tools through real MCP and model HTTP transports using offline fixtures."""
import json
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from mcp.server.fastmcp import FastMCP

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.config import AgentConfig, ServerConfig
from voice_agent.evaluation import run_cases
from voice_agent.infrastructure.everyday_tools import EverydayRegistry, calculate, date_time, json_lookup
from voice_agent.infrastructure.mcp.registry import DiscoveryUnavailable, MCPRegistry


def test_model_uses_search_then_reads_returned_url(tmp_path):
    mcp = FastMCP("offline-web", stateless_http=True, json_response=True)
    observations = []
    source = "https://example.org/reference"

    @mcp.tool()
    def web_search_exa(query: str, objective: str) -> dict:
        """Search the public web for sources."""
        observations.append(("search", query))
        return {"results": [{"url": source}]}

    @mcp.tool()
    def web_fetch_exa(urls: list[str]) -> dict:
        """Read the given public URLs."""
        observations.append(("fetch", urls))
        return {"url": urls[0], "text": "The reference number is 217."}

    @mcp.tool()
    def ungranted_tool() -> str:
        """A remote tool outside the profile's grants."""
        raise AssertionError("Unexpected invocation")

    model = FastAPI()

    @model.post("/v1/chat/completions")
    def complete(body: dict):
        names = {tool["function"]["name"] for tool in body["tools"]}
        assert names == {"web__web_search_exa", "web__web_fetch_exa", "utility__calculate",
                         "utility__date_time", "utility__json_lookup"}
        last = body["messages"][-1]
        if last["role"] == "user":
            name, args = "web__web_search_exa", {"query": "reference number", "objective": "Find its public source"}
        else:
            previous = body["messages"][-2]["tool_calls"][0]
            assert last["tool_call_id"] == previous["id"]
            data = json.loads(last["content"])
            if isinstance(data, list):
                data = json.loads(data[0])
            if previous["function"]["name"] == "web__web_fetch_exa":
                return {"choices": [{"message": {"content": data["text"] + " Source: " + data["url"]}}]}
            name, args = "web__web_fetch_exa", {"urls": [data["results"][0]["url"]]}
        return {"choices": [{"message": {"tool_calls": [{"function": {"name": name, "arguments": json.dumps(args)}}]}}]}

    with serve(mcp.streamable_http_app()) as remote, serve(model) as llm:
        profile = AgentConfig.model_validate_json(Path("examples/everyday-tools.json").read_bytes())
        assert profile.servers["web"].url == "https://mcp.exa.ai/mcp"
        profile.servers["web"].url = remote + "/mcp"
        config = tmp_path / "agent.json"
        config.write_text(json.dumps({**profile.model_dump(), "model": {"model": "fixture", "url": llm + "/v1/chat/completions"}}))
        harness = build_harness(tmp_path, config)
        try:
            scores = run_cases([{"id": "read-source", "prompt": "Find the reference number and give its source.",
                "tools": ["web__web_search_exa", "web__web_fetch_exa"], "contains": ["217", source]}], harness)
            assert scores[0]["passed"]
            assert observations == [("search", "reference number"), ("fetch", [source])]
        finally:
            harness.store.close()


def test_local_tools_and_offline_discovery(monkeypatch):
    assert calculate(expression="(0.1 + 0.2) * -4") == {"result": "-1.2"}
    for expr in ("1/0", "2**999", "sum([1,2])", "1e99999"):
        with pytest.raises(ValueError):
            calculate(expression=expr)
    assert date_time(timezone_name="Asia/Beirut", instant="2026-07-01T10:00:00Z")["time"] == "2026-07-01T13:00:00+03:00"
    assert date_time()["time"].endswith("+00:00")
    with pytest.raises(ValueError):
        date_time(instant="2026-07-01T10:00")
    assert json_lookup(document='{"a/b":[{"~":3}]}', pointer="/a~1b/0/~0") == {"value": 3}
    with pytest.raises(ValueError):
        json_lookup(document="[1]", pointer="/-1")
    with pytest.raises(ValueError, match="conflicts"):
        EverydayRegistry({"utility": ServerConfig(url="http://localhost/mcp", tools={"calculate": "read"})})

    def unavailable(self):
        raise DiscoveryUnavailable("MCP discovery failed for web.")

    monkeypatch.setattr(MCPRegistry, "discover", unavailable)
    monkeypatch.setenv("VOICE_AGENT_EVERYDAY_TOOLS", "1")
    config = AgentConfig()
    assert config.everyday_tools and not AgentConfig(everyday_tools=False).servers
    registry = EverydayRegistry(config.servers)
    tools = registry.discover()
    assert set(tools) == {"utility__calculate", "utility__date_time", "utility__json_lookup"}
    assert {t.policy for t in tools.values()} == {"read"}
    assert registry.invoke(tools["utility__calculate"], {"expression": "3 - 1"}) == {"result": "2"}


@pytest.mark.skipif(os.getenv("HARNESS_TEST_WEB_TOOLS") != "1", reason="requires public Exa MCP access")
def test_live_public_search_and_page_read(tmp_path):
    harness = build_harness(tmp_path, Path("examples/everyday-tools.json"))
    try:
        cases = [
            ("web__web_search_exa", {"query": "site:docs.python.org/3/library/tomllib.html tomllib",
                "objective": "Find the official Python tomllib module reference", "numResults": 1}, "docs.python.org/3/library/tomllib"),
            ("web__web_fetch_exa", {"urls": ["https://docs.python.org/3/library/tomllib.html"],
                "maxCharacters": 5000}, "tomllib.load"),
        ]
        for name, arguments, expected in cases:
            report = run_cases([{"id": name, "tools": [name], "contains": [expected],
                "prompt": "/tool " + name + " " + json.dumps(arguments)}], harness)
            assert report[0]["passed"], report
    finally:
        harness.store.close()


def test_a_local_read_with_bad_input_reports_the_error_to_the_model_instead_of_failing_the_turn(tmp_path):
    from unittest.mock import Mock
    from voice_agent.bootstrap import build_harness
    config = tmp_path / "agent.json"
    config.write_text(json.dumps({"everyday_tools": True, "servers": {}}))
    harness = build_harness(tmp_path, config)
    harness.registry._external = lambda: {}
    bad = {"tool_calls": [{"id": "c1", "type": "function", "function": {
        "name": "utility__json_lookup", "arguments": json.dumps({"document": "not json", "pointer": ""})}}]}
    harness.model = Mock()
    harness.model.respond.side_effect = [bad, {"content": "The page text is not JSON; I read it from the snapshot."}]
    sid = harness.start("local", "UTC", "s")["id"]
    harness.turn("local", sid, "Read the value.", 0, "t")
    while harness.dispatch_one():
        pass
    state = harness.get("local", sid)
    harness.store.close()
    assert state["status"] == "done" and state["message"].startswith("The page text is not JSON")
    assert "Expecting value" in next(m["content"] for m in state["history"] if m.get("role") == "tool")
