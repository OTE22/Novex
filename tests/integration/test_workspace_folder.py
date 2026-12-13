"""Every presentation adapter starts and steers sessions through the same harness workspace behaviour."""
import json
import os
import shutil

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from voice_agent.bootstrap import build_harness
from voice_agent.config import AgentConfig
from voice_agent.presentation.api import create_app
from voice_agent.presentation.cli.terminal import share_launch_folder


def profile(tmp_path, **extra):
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    (project / "README.md").write_text("# Demo project")
    config = tmp_path / "profile.json"
    config.write_text(json.dumps({"chat_file_browsing": True, "workspace_folder": "project", **extra}))
    return config, project


def test_operator_sessions_start_with_the_workspace_folder_from_every_entry(tmp_path):
    config, project = profile(tmp_path)
    harness = build_harness(tmp_path, config)
    first = harness.start("local", "UTC", "start-1")
    assert first["shared_path"] == {"path": str(project.resolve()), "kind": "folder", "name": "project"}
    # A retried start command returns the same session instead of a second one.
    assert harness.start("local", "UTC", "start-1")["id"] == first["id"]
    # Evaluation and other credentials never receive the operator's files.
    assert "shared_path" not in harness.start("evaluation", "UTC", "start-2")
    with TestClient(create_app(harness, {"local": "l" * 32, "other": "o" * 32}, worker=False)) as client:
        def start(token, key):
            return client.post("/sessions", json={"command_id": key, "timezone": "UTC"},
                               headers={"Authorization": "Bearer " + token * 32}).json()
        web = start("l", "web")
        assert web["shared_path"]["path"] == str(project.resolve())
        tools = client.get("/tools", params={"session": web["id"]}, headers={"Authorization": "Bearer " + "l" * 32}).json()
        assert {"repo__ls", "repo__read"} <= {tool["name"] for tool in tools}
        assert "shared_path" not in start("o", "other")
    # A folder removed after startup leaves new sessions unshared instead of failing them.
    shutil.rmtree(project)
    assert "shared_path" not in harness.start("local", "UTC", "start-3")


def test_typed_repo_commands_share_the_same_route_for_every_adapter(tmp_path):
    config, project = profile(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    harness = build_harness(tmp_path, config)
    sid = harness.start("local", "UTC", "start")["id"]
    state = harness.submit("local", sid, f'/repo "{other}"', 0, "share")
    assert state["shared_path"]["name"] == "other" and state["status"] == "done"
    # The command is idempotent and bound to the revision it was typed against.
    assert harness.submit("local", sid, f'/repo "{other}"', 0, "share")["revision"] == state["revision"]
    with pytest.raises(ValueError):
        harness.submit("local", sid, f'/repo "{project}"', 0, "stale")
    assert harness.share_request("summarize the README") is None
    assert harness.share_request("/repo") == "" and harness.share_request("/repo --clear") == "--clear"
    cleared = harness.submit("local", sid, "/repo --clear", state["revision"], "clear")
    assert "shared_path" not in cleared
    ordinary = harness.submit("local", sid, "what is in the folder?", cleared["revision"], "ask")
    assert ordinary["status"] == "queued"


def test_linked_chat_typed_repo_shares_but_voice_transcripts_do_not(tmp_path, monkeypatch):
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET"):
        monkeypatch.setenv(key, "fixture")
    config, project = profile(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    sid = build_harness(tmp_path, config).start("local", "UTC", "start")["id"]
    linked = tmp_path / "linked.json"
    linked.write_text(json.dumps({**json.loads(config.read_text()),
                                  "channels": {"telegram": {"sender": "42", "session": sid}}}))
    harness = build_harness(tmp_path, linked)
    channels = harness.channels
    channels.incoming("telegram", 42, "m1", f'/repo "{other}"')
    assert harness.get("local", sid)["shared_path"]["name"] == "other"
    # Delivery retries reuse the platform message id, so the command applies once.
    revision = harness.get("local", sid)["revision"]
    channels.incoming("telegram", 42, "m1", f'/repo "{other}"')
    assert harness.get("local", sid)["revision"] == revision
    # Speech transcribed from a voice note is an ordinary request, never a file selection.
    channels.incoming("telegram", 42, "m2", f'/repo "{project}"', allow_decision=False)
    state = harness.get("local", sid)
    assert state["shared_path"]["name"] == "other" and state["status"] == "queued"
    # Other senders are ignored.
    channels.incoming("telegram", 7, "m3", "/repo --clear")
    assert harness.get("local", sid)["revision"] == state["revision"]


def test_workspace_folder_is_validated_at_startup(tmp_path):
    with pytest.raises(ValidationError, match="requires chat_file_browsing"):
        AgentConfig(workspace_folder="project")
    config = tmp_path / "profile.json"
    config.write_text(json.dumps({"chat_file_browsing": True, "workspace_folder": "missing"}))
    with pytest.raises(ValueError, match="unavailable"):
        build_harness(tmp_path, config)


def test_terminal_does_not_repeat_the_folder_a_session_starts_with(tmp_path):
    calls = []
    def request(path, body=None):
        calls.append((path, body))
        return {"id": "s", "revision": 1}
    state = {"id": "s", "revision": 0, "shared_path": {"path": str(tmp_path), "kind": "folder"}}
    assert share_launch_folder(request, state, tmp_path) is state and calls == []
    other = tmp_path / "launch"
    other.mkdir()
    share_launch_folder(request, state, other)
    assert calls and calls[0][1]["text"] == f'/repo "{other}"'
    assert os.path.normcase(str(other)) in os.path.normcase(calls[0][1]["text"])


def test_older_operator_chats_adopt_the_folder_on_their_next_typed_request(tmp_path):
    config, project = profile(tmp_path)
    plain = tmp_path / "plain.json"
    plain.write_text(json.dumps({"chat_file_browsing": True}))
    before = build_harness(tmp_path, plain)
    old, cleared, spoken = (before.start("local", "UTC", key)["id"] for key in ("old", "cleared", "spoken"))
    assert all("shared_path" not in before.get("local", sid) for sid in (old, cleared, spoken))
    state = before.submit("local", cleared, f'/repo "{project}"', 0, "pick")
    before.submit("local", cleared, "/repo --clear", state["revision"], "clear")
    before.store.close()
    harness = build_harness(tmp_path, config)
    state = harness.submit("local", old, "read the readme file", 0, "ask")
    assert state["shared_path"]["path"] == str(project.resolve()) and state["status"] == "queued"
    note, request = state["history"][-2:]
    assert note == {"role": "assistant", "content": "Shared folder for read-only browsing: project."}
    assert request["role"] == "user" and request["content"] == "read the readme file"
    # The adoption is part of the idempotent turn command, so a retry changes nothing.
    assert harness.submit("local", old, "read the readme file", 0, "ask") == state
    # An explicit /repo --clear is respected.
    current = harness.get("local", cleared)
    assert "shared_path" not in harness.submit("local", cleared, "hello", current["revision"], "hello")
    # Speech and webhook turns never grant files.
    assert "shared_path" not in harness.turn("local", spoken, "read the readme file", 0, "voice")


def test_model_only_requests_repo_when_no_selection_is_shared(tmp_path):
    from unittest.mock import Mock
    config, project = profile(tmp_path)
    h = build_harness(tmp_path / "data", config)
    h.model = Mock(spec=["respond"])
    h.model.respond.return_value = {"content": "ok"}
    try:
        sid = h.start("local", "UTC", "s")["id"]
        source = project / "code.txt"
        source.write_text("hello")
        (project / "AGENTS.md").write_text("Use project conventions.")
        for n, selection in enumerate((project, source, "--clear")):
            state = h.share_repository("local", sid, str(selection), h.get("local", sid)["revision"], f"share{n}")
            h.turn("local", sid, "explain it", state["revision"], f"turn{n}")
            assert h.dispatch_one()
            prompt = h.model.respond.call_args.args[0][0]["content"]
            assert ("ask them to type /repo" in prompt) == (selection == "--clear")
            if selection == project:
                assert "Use project conventions." in prompt
    finally:
        h.store.close()
