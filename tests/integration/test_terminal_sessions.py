"""Exercise terminal session navigation, inspection and late events across a switch."""
import os
import subprocess
import sys
from threading import Event
from unittest.mock import Mock

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app
from voice_agent.presentation.cli.terminal import run_terminal


def test_terminal_session_commands_over_http(tmp_path):
    harness = build_harness(tmp_path)
    harness.model = Mock()
    harness.model.respond.return_value = {"content": "reviewed", "usage": {"total_tokens": 17}}
    original = harness.start("alice", "Asia/Beirut", "start")["id"]
    private = harness.start("bob", "UTC", "start")["id"]
    harness.turn("alice", original, "original question", 0, "turn")
    harness.dispatch_one()
    token = "a" * 32
    commands = ["/help", "/sessions", "/resume", "/history", "/stats", "/usage", "/model", "/clear",
                "second conversation", "/new", "/history", "/usage", "/resume " + original, "/history",
                "/resume " + private, "/resume ../configuration", "/bogus", "//literal", "/quit"]
    with serve(create_app(harness, {"alice": token, "bob": "b" * 32}, worker=False)) as base:
        result = subprocess.run([sys.executable, "-m", "voice_agent.cli", "resume", original],
                                input="\n".join(commands) + "\n", text=True, capture_output=True,
                                env={**os.environ, "VOICE_AGENT_URL": base, "VOICE_AGENT_TOKEN": token,
                                     "NO_PROXY": "127.0.0.1"}, timeout=30, check=True)
        assert "Novex" in result.stdout.splitlines()[0]
        assert "/resume [ID]" in result.stdout and "Model: unconfigured" in result.stdout
        assert "/usage, /stats" in result.stdout
        assert result.stdout.count("User turns: 1") == 2
        assert result.stdout.count('Reported usage: {"total_tokens": 17}') == 2
        assert "User turns: 0" in result.stdout and "Reported usage: unreported" in result.stdout
        assert result.stdout.count("[user] original question") == 2 and "No messages yet." in result.stdout
        assert "HTTP 404" in result.stderr and "Unknown command" in result.stderr and "Invalid session ID" in result.stderr
        assert private not in result.stdout
        sessions = harness.sessions("alice")
        assert len(sessions) == 3 and all(s["timezone"] == "Asia/Beirut" for s in sessions)
        assert harness.get("alice", original)["history"][-1]["content"] == "/literal"
        assert sorted(len(s["history"]) for s in sessions if s["id"] != original) == [0, 1]
        assert harness.get("bob", private)["sequence"] == 1


def test_late_event_from_previous_session_cannot_change_approval(monkeypatch, capsys):
    old = {"id": "old", "sequence": 1, "revision": 0, "status": "ready", "pending": None,
           "timezone": "UTC", "message": "Ready"}
    new = {**old, "id": "new", "revision": 5, "status": "awaiting_approval"}
    reading, release, polled_new = Event(), Event(), Event()
    decisions = []

    def request(path, body=None):
        if path == "/configuration":
            return {"name": "Desk Agent"}
        if path == "/sessions/old":
            return old
        if path == "/sessions/new":
            return new
        if path.startswith("/sessions/old/events"):
            reading.set()
            assert release.wait(5)
            return [{"kind": "approved", "state": {**old, "message": "stale update", "sequence": 9, "revision": 8}}]
        if path.startswith("/sessions/new/events"):
            polled_new.set()
            return []
        assert path == "/sessions/new/decisions"
        decisions.append(body)
        return {**new, "status": "approved", "sequence": 2}

    commands = iter(["/resume new", "/approve", "/exit"])

    def respond(prompt):
        command = next(commands)
        if command == "/resume new":
            assert reading.wait(5)
        if command == "/approve":
            release.set()
            assert polled_new.wait(5)
        return command

    monkeypatch.setattr("builtins.input", respond)
    try:
        run_terminal(request, "old", "UTC")
    finally:
        release.set()
    assert len(decisions) == 1
    assert decisions[0]["action"] == "approve" and decisions[0]["revision"] == 5 and decisions[0]["command_id"]
    assert "stale update" not in capsys.readouterr().out
