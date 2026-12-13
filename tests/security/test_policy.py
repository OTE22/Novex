from fastapi.testclient import TestClient

from voice_agent.application.harness.subagent_manager import DelegatingRegistry
from voice_agent.application.ports import Tool
from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app


def test_viewer_cannot_approve_or_create(tmp_path,monkeypatch):
    monkeypatch.setenv("VOICE_AGENT_VIEWER_TOKEN","v"*32)
    app = create_app(build_harness(tmp_path),{"local":"x"*32},worker=False)
    with TestClient(app) as client:
        client.headers["Authorization"]="Bearer "+"v"*32
        assert client.get("/sessions").status_code == 200
        assert client.post("/sessions",json={"timezone":"UTC","command_id":"x"}).status_code == 403


def test_delegation_hides_write_tools():
    class Registry:
        """Advertises one read and one write to exercise child grants."""
        def discover(self):
            return {p: Tool(p,p,{"type":"object"},p,p) for p in ("read","confirm")}
        def invoke(self,tool,args):
            assert tool.policy == "read"
            return "result"

    class Model:
        """Uses one authorized read, then synthesizes the returned evidence."""
        def respond(self,messages,tools,on_text=None):
            assert "confirm" not in tools
            if not any(m["role"] == "tool" for m in messages):
                assert set(tools) == {"read", "share_finding"}
                return {"tool_calls":[{"id":"c","type":"function","function":{"name":"read","arguments":"{}"}}]}
            # After the single authorized read the helper may still publish its evidence.
            assert set(tools) == {"share_finding"}
            return {"content":"report"}

    registry = DelegatingRegistry(Registry(), Model())
    tool = registry.discover()["delegate_research"]
    results = registry.invoke(tool,{"objectives":["one","two"]})
    assert [r["answer"] for r in results] == ["report","report"]
