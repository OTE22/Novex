"""Local MCP servers started by command keep their state, return screenshots as artifacts and obey approval modes."""
import base64
import functools
import http.server
import json
import os
from pathlib import Path
import shutil
import sys
import threading
from types import SimpleNamespace

from pydantic import ValidationError
import pytest

from voice_agent.application.artifacts import extract_artifacts
from voice_agent.application.harness.agent_loop import verify_request
from voice_agent.application.harness.permission_modes import standing_approval, upgrade_mode
from voice_agent.application.harness.tool_executor import validate_call
from voice_agent.config import ServerConfig
from voice_agent.infrastructure.mcp.registry import MCPRegistry

FIXTURE = str(Path(__file__).with_name("stdio_fixture_server.py"))
TOOLS = {"remember": "confirm", "recall": "read", "screenshot": "read", "secrets": "read", "stall": "read"}


def text(result):
    """FastMCP returns a string result as structured content."""
    return result["result"] if isinstance(result, dict) else result[0]


@pytest.fixture
def registry(monkeypatch, tmp_path):
    monkeypatch.setenv("NOVEX_TEST_API_KEY", "must-not-leak")
    config = ServerConfig(command=[sys.executable, FIXTURE], env={"FIXTURE_MODE": "local"}, tools=TOOLS,
                          auto_mode=["remember"], tool_timeout_seconds=5)
    registry = MCPRegistry({"fixture": config})
    registry.stdio.workdir = tmp_path / "mcp"
    yield registry
    registry.stdio.close()


def test_a_command_server_keeps_one_process_and_its_state(registry):
    tools = registry.discover()
    assert set(tools) == {f"fixture__{name}" for name in TOOLS}
    assert tools["fixture__remember"].policy == "confirm" and tools["fixture__recall"].policy == "read"
    registry.invoke(tools["fixture__remember"], {"value": "page-open"})
    first = text(registry.invoke(tools["fixture__recall"], {}))
    assert first.startswith("page-open pid=")
    assert text(registry.invoke(tools["fixture__recall"], {})) == first
    # The child gets the system environment plus env, and none of the service's credentials.
    assert text(registry.invoke(tools["fixture__secrets"], {})) == "clean local"
    # It runs in its own folder under the service data, not in the service's working folder.
    assert (registry.stdio.workdir / "fixture").is_dir()


def test_images_become_bounded_artifacts(registry):
    tools = registry.discover()
    result = registry.invoke(tools["fixture__screenshot"], {})
    assert result["content"] == ["captured"] and result["artifacts"][0]["name"] == "screenshot-1.png"
    stored, records = extract_artifacts(result, "call1")
    assert stored["artifacts"] == [{"id": "call1-0", "name": "screenshot-1.png", "bytes": 70}]
    assert base64.b64decode(records[0][2]).startswith(b"\x89PNG")
    big = base64.b64encode(b"x" * (3 * 1024 * 1024)).decode()
    with pytest.raises(ValueError):
        extract_artifacts({"artifacts": [{"name": "huge.png", "base64": big}]}, "c")
    with pytest.raises(ValueError):
        extract_artifacts({"artifacts": [{"name": "data.bin", "base64": base64.b64encode(b"x" * 70000).decode()}]}, "c")


def test_a_timed_out_call_restarts_the_server_cleanly(registry):
    tools = registry.discover()
    registry.invoke(tools["fixture__remember"], {"value": "before"})
    with pytest.raises(Exception):
        registry.invoke(tools["fixture__stall"], {"seconds": 30})
    # The stalled process was closed; the next call starts a fresh one without the old state.
    assert text(registry.invoke(tools["fixture__recall"], {})).startswith("nothing pid=")


def test_auto_mode_runs_only_listed_local_tools_and_never_remote_turns(registry):
    auto = {"approval_mode": "auto"}
    listed = {"tool": "fixture__remember", "policy": "confirm", "arguments": {}}
    other = {"tool": "fixture__other", "policy": "confirm", "arguments": {}}
    assert standing_approval(auto, listed, registry.auto_tools) == "auto"
    assert standing_approval(auto, other, registry.auto_tools) is None
    assert standing_approval({"approval_mode": "accept-edits"}, listed, registry.auto_tools) is None
    assert upgrade_mode({"approval_mode": "manual"}, listed, registry.auto_tools) == "auto"
    assert standing_approval({**auto, "remote_turn": True}, listed, registry.auto_tools) is None


def test_command_server_configuration_is_strict():
    base = {"tools": {"a": "confirm"}}
    for bad in ({}, {"url": "https://x.example/mcp", "command": ["npx"]}, {"command": [""]},
                {"command": ["npx"], "token_env": "X_TOKEN"}, {"command": ["npx"], "env": {"API_KEY": "x"}},
                {"command": ["npx"], "env": {"lower": "x"}}, {"command": ["npx"], "auto_mode": ["missing"]},
                {"command": ["npx"], "tools": {"a": "read"}, "auto_mode": ["a"]}):
        with pytest.raises(ValidationError):
            ServerConfig.model_validate({**base, **bad})
    assert ServerConfig.model_validate({**base, "url": "http://127.0.0.1:8931/mcp"}).command is None


def test_verify_expands_to_an_instruction():
    assert verify_request("summarize the README") == "summarize the README"
    assert "repo__verify" in verify_request("/verify")
    page = verify_request("/verify http://127.0.0.1:5173/")
    assert "http://127.0.0.1:5173/" in page and "screenshot" in page and "Do not change any files" in page


def test_playwright_screenshots_remain_inline_on_discovery_and_dispatch(monkeypatch):
    schema = {"type": "object", "properties": {"filename": {"type": "string"}, "type": {"type": "string"}}}
    entry = SimpleNamespace(name="browser_take_screenshot", inputSchema=schema, description="Capture", annotations=None)
    config = ServerConfig(command=["fixture"], tools={entry.name: "read"})
    registry = MCPRegistry({"browser": config})
    monkeypatch.setattr(registry.stdio, "call", lambda *args: [entry])
    tool = registry.discover()["browser__browser_take_screenshot"]
    assert "filename" not in tool.schema["properties"] and "filename" in schema["properties"]
    assert registry.discover_call(tool.name)[tool.name] == tool
    validate_call(tool, {"type": "png"})
    with pytest.raises(ValueError, match="additionalProperties"):
        validate_call(tool, {"filename": "page.png"})


def browser_ready():
    return os.environ.get("HARNESS_TEST_BROWSER_MCP") == "1" and shutil.which("npx")


@pytest.mark.skipif(not browser_ready(), reason="requires npx, Chrome and cached @playwright/mcp (HARNESS_TEST_BROWSER_MCP=1)")
def test_playwright_mcp_drives_a_real_page_and_takes_a_screenshot(tmp_path):
    (tmp_path / "index.html").write_text("<title>Fixture</title><h1>Hello Novex</h1>"
                                         "<button onclick=\"document.body.dataset.done=1;console.error('clicked')\">Go</button>")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    config = ServerConfig(command=["npx", "-y", "@playwright/mcp@0.0.87", "--headless", "--isolated", "--browser", "chrome"],
                          tools={"browser_navigate": "confirm", "browser_snapshot": "read", "browser_click": "confirm",
                                 "browser_take_screenshot": "read", "browser_console_messages": "read"},
                          tool_timeout_seconds=90)
    registry = MCPRegistry({"browser": config})
    registry.stdio.workdir = tmp_path / "mcp"
    try:
        tools = registry.discover()
        registry.invoke(tools["browser__browser_navigate"], {"url": url})
        snapshot = json.dumps(registry.invoke(tools["browser__browser_snapshot"], {}))
        assert "Hello Novex" in snapshot
        ref = snapshot.split('button \\"Go\\" [ref=')[1].split("]")[0]
        registry.invoke(tools["browser__browser_click"], {"element": "Go button", "target": ref})
        assert "clicked" in json.dumps(registry.invoke(tools["browser__browser_console_messages"], {"level": "error"}))
        screenshot = tools["browser__browser_take_screenshot"]
        assert "filename" not in screenshot.schema["properties"]
        shot = registry.invoke(screenshot, {"type": "png"})
        _, records = extract_artifacts(shot, "shot")
        assert records and base64.b64decode(records[0][2]).startswith(b"\x89PNG")
    finally:
        registry.stdio.close()
        httpd.shutdown()


DEVTOOLS = ["npx", "-y", "chrome-devtools-mcp@1.16.0", "--headless", "--isolated", "--no-usage-statistics",
            "--no-performance-crux", "--no-page-id-routing", "--no-javascript-evaluation", "--no-file-navigations",
            "--screenshotFormat", "jpeg", "--screenshotMaxWidth", "1280"]


@pytest.mark.skipif(not browser_ready(), reason="requires npx, Chrome and cached chrome-devtools-mcp (HARNESS_TEST_BROWSER_MCP=1)")
def test_chrome_devtools_mcp_reports_console_network_screenshot_and_performance(tmp_path):
    (tmp_path / "index.html").write_text("<title>Fixture</title><h1>Hello DevTools</h1>"
                                         "<script>console.error('boom'); fetch('/missing.json')</script>")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    config = ServerConfig(command=DEVTOOLS, tool_timeout_seconds=120, tools={
        "new_page": "confirm", "take_snapshot": "read", "list_console_messages": "read",
        "list_network_requests": "read", "take_screenshot": "read", "performance_start_trace": "confirm"})
    registry = MCPRegistry({"devtools": config})
    registry.stdio.workdir = tmp_path / "mcp"
    try:
        tools = registry.discover()
        registry.invoke(tools["devtools__new_page"], {"url": url})
        assert "Hello DevTools" in json.dumps(registry.invoke(tools["devtools__take_snapshot"], {}))
        assert "boom" in json.dumps(registry.invoke(tools["devtools__list_console_messages"], {}))
        assert "missing.json" in json.dumps(registry.invoke(tools["devtools__list_network_requests"], {}))
        _, records = extract_artifacts(registry.invoke(tools["devtools__take_screenshot"], {}), "shot")
        assert records[0][1].endswith(".jpg") and base64.b64decode(records[0][2])[:2] == b"\xff\xd8"
        trace = json.dumps(registry.invoke(tools["devtools__performance_start_trace"], {"reload": True, "autoStop": True}))
        assert "performance trace" in trace.lower()
        # A refused call returns the reason, so the model can correct it.
        assert "error" in registry.invoke(tools["devtools__new_page"], {"url": "file:///C:/Windows/win.ini"})
    finally:
        registry.stdio.close()
        httpd.shutdown()
