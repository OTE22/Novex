"""Network fixtures isolate external providers from the agent under test."""
from contextlib import contextmanager
import socket
from threading import Thread
from time import monotonic, sleep

import pytest
import uvicorn
from mcp.server.fastmcp import FastMCP


@contextmanager
def serve(app, **config):
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", **config))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and monotonic() < deadline:
                sleep(0.01)
            assert server.started
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            thread.join(timeout=15)
            assert not thread.is_alive()


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path_factory, monkeypatch):
    """The developer's own user-wide and managed Novex settings never leak into a test."""
    folder = tmp_path_factory.mktemp("settings")
    monkeypatch.setenv("NOVEX_USER_SETTINGS", str(folder / "absent-user.json"))
    monkeypatch.setenv("NOVEX_MANAGED_SETTINGS", str(folder / "absent-managed.json"))
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)


@pytest.fixture
def provider():
    calls = []
    mcp = FastMCP("external-test-provider", stateless_http=True, json_response=True)

    @mcp.tool()
    def list_events(day: str) -> dict:
        """Return events from the external calendar fixture for the requested day."""
        calls.append(("read", day))
        return {"events": [{"title": "Design review", "day": day}]}

    @mcp.tool()
    def add_note(text: str) -> str:
        """Record a note in the external test service."""
        calls.append(("write", text))
        return "Saved"

    with serve(mcp.streamable_http_app()) as base:
        yield base + "/mcp", calls


@pytest.fixture(autouse=True)
def isolated_runtime_environment(monkeypatch):
    for name in ("NOVEX_FEEDBACK_URL", "NOVEX_FEEDBACK_TOKEN",
                 "VOICE_AGENT_DATABASE_URL", "VOICE_AGENT_REDIS_URL", "VOICE_AGENT_VIEWER_TOKEN", "DEEPGRAM_API_KEY",
                 "VOICE_AGENT_REALTIME_KEY", "VOICE_AGENT_REALTIME_MODEL", "VOICE_AGENT_WEBRTC",
                 "VOICE_AGENT_TWILIO_URL", "VOICE_AGENT_EVERYDAY_TOOLS", "OPIK_API_KEY", "OPIK_WORKSPACE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def isolated_novex_home(tmp_path_factory, monkeypatch):
    """Tests never read the operator's own Novex home (skills, settings) and never write to it."""
    monkeypatch.setenv("NOVEX_HOME", str(tmp_path_factory.mktemp("novex-home")))
