"""Exercise terminal session navigation, inspection and late events across a switch."""
import os
import subprocess
import sys
from threading import Event
from time import sleep
from unittest.mock import Mock

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.infrastructure.chat_files import ChatFileRegistry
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
    commands = ["/help", "/sessions", "/resume", "/history", "/stats", "/context", "/model", "/new",
                "second conversation", "/new", "/history", "/context", "/resume " + original, "/history",
                "/resume " + private, "/resume ../configuration", "/bogus", "//literal", "/quit", "/exit"]
    with serve(create_app(harness, {"alice": token, "bob": "b" * 32}, worker=False)) as base:
        result = subprocess.run([sys.executable, "-m", "voice_agent.cli", "resume", original],
                                input="\n".join(commands) + "\n", text=True, capture_output=True,
                                env={**os.environ, "VOICE_AGENT_URL": base, "VOICE_AGENT_TOKEN": token,
                                     "NO_PROXY": "127.0.0.1"}, timeout=30, check=True)
        assert "Novex" in result.stdout.splitlines()[0]
        assert "/resume ID" in result.stdout and "Model: unconfigured" in result.stdout
        assert "Add the session ID: /resume ID" in result.stdout and "/context [explain]" in result.stdout
        assert "/stats is now /cost." in result.stderr and "/quit is now /exit." in result.stderr
        assert result.stdout.count("User turns: 1") == 1 and "User turns: 0" in result.stdout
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


def test_ordinary_input_refreshes_revision_and_retries_worker_race(monkeypatch):
    state = {"id": "abc", "sequence": 1, "revision": 17, "status": "failed", "pending": None,
             "history": [], "timezone": "UTC", "message": "Earlier failure."}
    attempts = []
    def request(path, body=None):
        if path == "/configuration":
            return {}
        if "/events?" in path:
            return []
        if path == "/sessions/abc":
            return dict(state)
        assert path == "/sessions/abc/turns"
        attempts.append(body)
        if len(attempts) == 1:
            state.update(revision=27, sequence=28)
            raise RuntimeError('HTTP 409: {"detail":"Session changed. Review the current revision."}')
        return {**state, "sequence": 29, "status": "queued"}

    commands = iter(["Explain AGENTS.md", "/exit"])
    def respond(prompt):
        state.update(revision=26, sequence=27)
        return next(commands)
    monkeypatch.setattr("builtins.input", respond)
    run_terminal(request, "abc", "UTC")
    assert [body["revision"] for body in attempts] == [26, 27]
    assert attempts[0]["command_id"] == attempts[1]["command_id"]


def test_approval_binds_to_proposal_that_arrived_while_typing(monkeypatch):
    ready = {"id": "abc", "sequence": 1, "revision": 2, "status": "done", "pending": None,
             "history": [], "timezone": "UTC", "message": "Earlier answer."}
    call = {"tool": "repo__edit", "arguments": {"path": "README.md", "old_text": "# Novex", "new_text": "# Novex by OTE22"},
            "identity": "x", "policy": "confirm", "id": "call-1"}
    proposal = {**ready, "sequence": 4, "revision": 4, "status": "awaiting_approval", "pending": call,
                "message": "Review tool and arguments."}
    delivered, decisions = Event(), []

    def request(path, body=None):
        if path == "/configuration":
            return {}
        if path == "/sessions/abc":
            return dict(proposal if delivered.is_set() else ready)
        if path == "/sessions/abc/progress" and body is None:
            return {"version": 1, "active": False}
        if "/events?" in path:
            if path.endswith("after=1"):
                delivered.set()
                return [{"kind": "tool_requested", "state": proposal}]
            return []
        assert path == "/sessions/abc/decisions"
        decisions.append(body)
        return {**proposal, "sequence": 5, "status": "approved", "pending": call}

    commands = iter(["y", "/exit"])
    def respond(prompt):
        command = next(commands)
        if command == "y":
            # The prompt began at revision 2; the proposal is shown while the operator is typing.
            assert delivered.wait(5)
            sleep(0.5)
        return command
    monkeypatch.setattr("builtins.input", respond)
    run_terminal(request, "abc", "UTC")
    assert [(d["action"], d["revision"]) for d in decisions] == [("approve", 4)]


def test_new_local_terminal_shares_launch_folder_through_repo_command(tmp_path, monkeypatch):
    harness = build_harness(tmp_path / "data")
    harness.chat_files = ChatFileRegistry
    folder = tmp_path / "my project"
    folder.mkdir()
    (folder / "AGENTS.md").write_text("rules", encoding="utf-8")
    calls = []

    def request(path, body=None):
        calls.append(path)
        if path == "/configuration":
            return {}
        if path == "/sessions":
            return harness.start("local", body["timezone"], body["command_id"])
        if "/events?" in path:
            return []
        sid = path.split("/")[2]
        if path == f"/sessions/{sid}":
            return harness.get("local", sid)
        assert path.endswith("/turns") and body["text"].startswith("/repo ")
        return harness.share_repository("local", sid, body["text"].split(maxsplit=1)[1], body["revision"], body["command_id"])

    monkeypatch.setattr("builtins.input", lambda prompt: "/exit")
    run_terminal(request, None, "UTC", folder)
    session = harness.sessions("local")[0]
    assert session["shared_path"]["path"] == str(folder.resolve()) and session["shared_path"]["kind"] == "folder"
    tools = harness.tools("local", session["id"])
    assert {"repo__ls", "repo__read"} <= {tool["name"] for tool in tools}

    calls.clear()
    run_terminal(request, session["id"], "UTC", folder)
    assert not any(path.endswith("/turns") for path in calls)


def test_terminal_modes_and_approval_answers(tmp_path, monkeypatch, capsys):
    """/mode, Shift+Tab's /mode next, and the y/a/n answers drive the real harness through the session API."""
    import json as _json
    from uuid import uuid4 as _uuid
    config = tmp_path / "profile.json"
    config.write_text('{"chat_file_browsing":true,"chat_file_editing":true}')
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("value = 'old'\n")
    harness = build_harness(tmp_path / "data", config)
    script = [("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"}),
              ("repo__shell", {"command": "git --version"}),
              ("repo__shell", {"command": "git push origin main"})]

    class Model:
        def respond(self, messages, tools, on_text=None):
            if not script:
                return {"content": "Finished."}
            name, arguments = script.pop(0)
            return {"tool_calls": [{"id": _uuid().hex, "type": "function",
                                    "function": {"name": name, "arguments": _json.dumps(arguments)}}]}
    harness.model = Model()
    sid = harness.start("local", "UTC", "s")["id"]
    harness.share_repository("local", sid, str(project), 0, "share")

    def request(path, body=None):
        if path == "/configuration":
            return {}
        base, _, query = path.partition("?")
        action = base.rsplit("/", 1)[-1]
        if action == "events":
            return harness.events("local", sid, int(query.split("=")[1]))
        if body is None:
            return harness.get("local", sid)
        if action == "manage":
            return harness.manage("local", sid, body["action"], body["value"], body["revision"], body["command_id"])
        if action == "decisions":
            return harness.decide("local", sid, body["action"], body["revision"], body["command_id"])
        assert action == "turns"
        return harness.turn("local", sid, body["text"], body["revision"], body["command_id"])

    def settle(status):
        while harness.dispatch_one():
            pass
        assert harness.get("local", sid)["status"] == status
        sleep(1.2)  # Let the reader display the latest state so answers bind to what is on screen.

    steps = iter([
        ("/mode", None), ("/mode next", None), ("/mode next", None), ("/mode manual", None),
        ("/mode accept-edits", None), ("/mode bogus", None),
        ("fix the value and check git", None),
        ("a", "awaiting_approval"),     # git --version: accept-edits cannot approve commands, auto can.
        ("a", "awaiting_approval"),     # git push: no mode approves it, so the answer is refused.
        ("n", None), ("/permissions", None), ("/exit", None)])
    previous = []

    def respond(prompt):
        text, wait_for = next(steps)
        if previous and previous[-1] == "fix the value and check git" or text == "n":
            settle("awaiting_approval")
        if previous and previous[-1] == "a" and text == "a":
            settle("awaiting_approval")
        previous.append(text)
        return text
    monkeypatch.setattr("builtins.input", respond)
    run_terminal(request, sid, "UTC")
    state = harness.get("local", sid)
    output = capsys.readouterr()
    assert "* manual" in output.out and "Mode: accept-edits" in output.out and "Mode: plan" in output.out
    assert "Choose manual, accept-edits, plan or auto." in output.err
    assert "No mode approves this kind of action" in output.err
    assert (project / "app.py").read_text() == "value = 'new'\n"
    assert state["status"] == "cancelled" and state["approval_mode"] == "auto"
    assert '"approval_mode": "auto"' in output.out
    kinds = [event["kind"] for event in harness.events("local", sid, 0)]
    assert kinds.count("mode_changed") == 5 and kinds.count("approved") == 1


def test_terminal_usage_thinking_and_budget_commands(tmp_path, monkeypatch, capsys):
    """/cost, /usage, /thinking and /budget raise work against the real harness without touching user preferences."""
    import json as _json
    from uuid import uuid4 as _uuid
    monkeypatch.setenv("VOICE_AGENT_CLIENT_DATA", str(tmp_path / "client"))
    config = tmp_path / "profile.json"
    config.write_text(_json.dumps({"budget": {"session_usd": 0.01}}))
    harness = build_harness(tmp_path / "data", config)

    class Model:
        def respond(self, messages, tools, on_text=None, on_progress=None):
            if on_progress:
                on_progress({"thinking": "Weighing the answer."})
            return {"content": "Answer.", "usage": {"prompt_tokens": 2000, "completion_tokens": 100, "cost": 0.01,
                                                    "completion_tokens_details": {"reasoning_tokens": 40}}}
    harness.model = Model()
    sid = harness.start("local", "UTC", "s")["id"]

    def request(path, body=None):
        if path == "/configuration":
            return {"budget": harness.budget}
        if path == "/configuration/account":
            return {"accounts": []}
        base, _, query = path.partition("?")
        action = base.rsplit("/", 1)[-1]
        if action == "events":
            return harness.events("local", sid, int(query.split("=")[1]))
        if action == "progress":
            return harness.live.get("local", sid)
        if action == "memory":
            return harness.memory("local", sid)
        if body is None:
            return harness.get("local", sid)
        if action == "manage":
            return harness.manage("local", sid, body["action"], body["value"], body["revision"], body["command_id"])
        assert action == "turns"
        return harness.turn("local", sid, body["text"], body["revision"], body["command_id"])

    def settle():
        while harness.dispatch_one():
            pass
        sleep(1)

    steps = iter(["first question", "/cost", "/context", "second question", "/budget", "/budget raise",
                  "third question", "/thinking full", "/thinking", "/thinking bogus", "/memory", "/exit"])

    def respond(prompt):
        text = next(steps)
        if text in {"/cost", "/budget", "/budget raise", "/thinking full", "/exit"}:
            settle()
        return text
    monkeypatch.setattr("builtins.input", respond)
    run_terminal(request, sid, "UTC")
    out, err = capsys.readouterr()
    assert "2k in · 100 out · 40 thinking" in out and "Cost        $0.0100" in out
    assert "User turns: 1" in out and "Last model context (characters):" in out
    assert "Paused:" in out and "session budget" in out and "Budget raised" in out
    assert "Thinking display: full" in out and "Choose off, summary, full or last." in err
    assert f"# Session {sid}" in out and "No model summary yet" in out
    assert "Project instructions: none" in out and "Saved preferences: 0 (manage with /memory set LABEL TEXT or /memory forget LABEL)" in out
    state = harness.get("local", sid)
    assert state["budget_raises"] == 1 and state["usage"]["calls"] == 2 and state["message"] == "Answer."
    assert (tmp_path / "client" / "terminal.sqlite3").exists()


def test_retyped_turn_after_lost_response_replays_original_command(monkeypatch):
    state = {"id": "abc", "sequence": 1, "revision": 5, "status": "idle", "pending": None,
             "history": [], "timezone": "UTC", "message": ""}
    receipts, attempts = {}, []
    def request(path, body=None):
        if path == "/configuration":
            return {}
        if "/events?" in path:
            return []
        if path == "/sessions/abc":
            return dict(state)
        assert path == "/sessions/abc/turns"
        attempts.append(dict(body))
        key = body["command_id"]
        if key in receipts:
            if receipts[key][0] != body:
                raise RuntimeError('HTTP 409: {"detail":"Command ID reused for a different request."}')
            return receipts[key][1]
        if body["revision"] != state["revision"]:
            raise RuntimeError('HTTP 409: {"detail":"Session changed. Review the current revision."}')
        state.update(revision=state["revision"] + 1, sequence=state["sequence"] + 1, status="queued")
        receipts[key] = (dict(body), dict(state))
        if len(attempts) == 1:
            raise RuntimeError("Service unavailable: connection reset.")
        return dict(state)

    commands = iter(["Run the tests", "Run the tests", "/exit"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(commands))
    run_terminal(request, "abc", "UTC")
    assert len(receipts) == 1
    assert attempts[0] == attempts[1]
    assert state["revision"] == 6


def test_retyped_turn_resubmits_when_original_never_committed():
    from voice_agent.presentation.cli.terminal import UnacknowledgedTurn, submit_chat_text
    state = {"revision": 3, "history": []}
    sent = []
    def request(path, body=None):
        if body is None:
            return dict(state)
        sent.append(dict(body))
        if body["revision"] != state["revision"]:
            raise RuntimeError('HTTP 409: {"detail":"Session changed. Review the current revision."}')
        return {"revision": state["revision"] + 1}
    memo = UnacknowledgedTurn()
    memo.remember("/sessions/abc", {"text": "hi", "command_id": "old", "revision": 2})
    receipt = submit_chat_text(request, "/sessions/abc", {"text": "hi", "command_id": "new"}, memo)
    assert receipt == {"revision": 4}
    assert [b["command_id"] for b in sent] == ["old", "new"]
    assert memo.entry is None
