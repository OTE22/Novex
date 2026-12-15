"""`novex mcp`: a remote server is checked, saved, used at once, kept across restarts and removed, operator only."""
import json
import os
from types import SimpleNamespace

from fastapi.testclient import TestClient
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
import pytest

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app
from voice_agent.presentation.cli.mcp_setup import choose, run_mcp

TOKEN = "remote-secret-token-123"
OPERATOR, GUEST = "o" * 32, "g" * 32


@pytest.fixture
def remote():
    """A Streamable HTTP MCP server that requires a bearer token."""
    mcp = FastMCP("remote-fixture", stateless_http=True, json_response=True)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def list_events(day: str) -> dict:
        """List events for a day."""
        return {"events": [day]}

    @mcp.tool()
    def add_event(title: str) -> str:
        """Create an event."""
        return "created"

    inner = mcp.streamable_http_app()

    async def guarded(scope, receive, send):
        if scope["type"] == "http" and dict(scope["headers"]).get(b"authorization") != f"Bearer {TOKEN}".encode():
            await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": b"bad token " + TOKEN.encode()})
            return
        await inner(scope, receive, send)

    guarded.router = inner.router
    with serve(guarded) as base:
        yield base + "/mcp"


def client(harness):
    return TestClient(create_app(harness, {"local": OPERATOR, "guest": GUEST}, worker=False))


def call(api, method, path, body=None, token=OPERATOR):
    response = api.request(method, path, json=body, headers={"Authorization": "Bearer " + token})
    return response.status_code, response.json() if response.content else None


def test_a_remote_server_is_checked_saved_used_at_once_kept_after_restart_and_removed(tmp_path, remote):
    root = tmp_path / "data"
    harness = build_harness(root)
    api = client(harness)
    status, error = call(api, "POST", "/configuration/mcp/probe", {"url": remote, "name": "cal"})
    assert status == 422 and TOKEN not in json.dumps(error)
    status, offered = call(api, "POST", "/configuration/mcp/probe", {"url": remote, "name": "cal", "token": TOKEN})
    assert status == 200 and {row["name"]: row["suggested"] for row in offered} == {
        "list_events": "read", "add_event": "confirm"}
    status, row = call(api, "PUT", "/configuration/mcp/cal",
                       {"url": remote, "token": TOKEN, "tools": {"list_events": "read", "add_event": "confirm"}})
    assert status == 200 and row["token"] == "saved" and row["token_env"] == "NOVEX_MCP_CAL_TOKEN"
    saved = (root / "config.json").read_text(encoding="utf-8")
    assert TOKEN not in saved and json.loads(saved)["servers"]["cal"]["token_env"] == "NOVEX_MCP_CAL_TOKEN"
    assert len(list((root / "provider-keys").glob("mcp-*.key"))) == 1
    if os.name == "nt":  # Windows protects the saved token with DPAPI.
        assert TOKEN.encode() not in next((root / "provider-keys").glob("mcp-*.key")).read_bytes()
    # Available without a restart, with the chosen policies.
    tools = harness.registry.discover()
    assert tools["cal__list_events"].policy == "read" and tools["cal__add_event"].policy == "confirm"
    assert harness.profile["servers"] == ["cal"] and harness.release["tool_policy"]
    assert call(api, "POST", "/configuration/mcp/cal/test")[1] == {
        "name": "cal", "available": ["add_event", "list_events"], "missing": []}
    harness.store.close()

    restarted = build_harness(root, root / "config.json")
    assert set(restarted.registry.discover()) >= {"cal__list_events", "cal__add_event"}
    api = client(restarted)
    assert call(api, "GET", "/configuration/mcp")[1][0]["token"] == "saved"
    assert call(api, "DELETE", "/configuration/mcp/cal")[0] == 200
    assert "cal__list_events" not in restarted.registry.discover()
    assert "servers" not in json.loads((root / "config.json").read_text(encoding="utf-8"))
    assert not list((root / "provider-keys").glob("mcp-*.key"))
    assert (root / "config.json.bak").exists()
    restarted.store.close()


def test_setup_is_operator_only_and_refuses_reserved_names_bad_urls_and_a_broken_profile(tmp_path, remote):
    root = tmp_path / "data"
    harness = build_harness(root)
    api = client(harness)
    assert call(api, "GET", "/configuration/mcp", token=GUEST)[0] == 403
    assert call(api, "PUT", "/configuration/mcp/cal", {"url": remote, "tools": {"x": "read"}}, token=GUEST)[0] == 403
    assert call(api, "PUT", "/configuration/mcp/repo", {"url": remote, "tools": {"x": "read"}})[0] == 422
    assert call(api, "PUT", "/configuration/mcp/Bad_Name", {"url": remote, "tools": {"x": "read"}})[0] == 422
    assert call(api, "PUT", "/configuration/mcp/cal", {"url": "http://example.com/mcp", "tools": {"x": "read"}})[0] == 422
    assert call(api, "PUT", "/configuration/mcp/cal", {"url": remote, "tools": {"x": "write"}})[0] == 422
    (root / "config.json").write_text("{ not json", encoding="utf-8")
    status, error = call(api, "PUT", "/configuration/mcp/cal", {"url": remote, "tools": {"x": "read"}})
    assert status == 422 and "not valid JSON" in error["detail"]
    assert (root / "config.json").read_text(encoding="utf-8") == "{ not json"
    assert harness.registry.servers == {}
    harness.store.close()


def test_the_cli_chooses_tools_from_flags_and_adds_through_the_service(monkeypatch, capsys):
    offered = [{"name": "list_events", "suggested": "read", "description": ""},
               {"name": "add_event", "suggested": "confirm", "description": ""}]
    flags = dict(allow="", read="", confirm="", token_env=None, token_stdin=False, no_token=True)
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: False, readline=lambda: TOKEN + "\n"))
    assert choose(offered, SimpleNamespace(**flags)) == {"list_events": "read"}
    assert choose(offered, SimpleNamespace(**{**flags, "allow": "all", "read": "add_event"})) == {
        "list_events": "read", "add_event": "read"}
    with pytest.raises(ValueError, match="does not offer"):
        choose(offered, SimpleNamespace(**{**flags, "allow": "delete_all"}))
    sent = []

    def request(path, body=None, *, method=None):
        sent.append((method or ("POST" if body is not None else "GET"), path, body))
        if path.endswith("/probe"):
            return offered
        if method == "PUT":
            return {"name": "cal", "url": "https://x/mcp", "local": False, "token_env": "NOVEX_MCP_CAL_TOKEN",
                    "token": "saved", "tools": body["tools"]}
        return []

    args = SimpleNamespace(operation="add", server="cal", url="https://x/mcp", **{**flags, "no_token": False,
                                                                                  "token_stdin": True, "allow": "all"})
    run_mcp(request, args)
    put = sent[-1]
    assert put[0] == "PUT" and put[1] == "/configuration/mcp/cal" and put[2]["token"] == TOKEN
    assert put[2]["tools"] == {"list_events": "read", "add_event": "confirm"}
    out = capsys.readouterr().out
    assert "Added." in out and TOKEN not in out and "no restart needed" in out
