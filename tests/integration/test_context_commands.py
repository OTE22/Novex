import json
import os
import subprocess
import sys
from unittest.mock import Mock

from fastapi.testclient import TestClient

from tests.conftest import serve
from voice_agent.application.harness.compaction import context_messages
from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app


def test_terminal_compacts_next_prompt_and_lists_active_skills(tmp_path):
    config = tmp_path / "agent.json"
    config.write_text(json.dumps({"skills_dir": "skills"}))
    for name, text in {"brief": "Use short answers.", "oversize": "x" * 8193}.items():
        directory = tmp_path / "skills" / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(text)
    harness = build_harness(tmp_path, config)
    harness.model = Mock()
    harness.model.respond.return_value = {"content": "A confirmed result. " * 100}
    sid = harness.start("alice", "UTC", "start")["id"]
    harness.turn("alice", sid, "Explain the results. " * 60, 0, "first")
    harness.dispatch_one()
    original = harness.get("alice", sid)
    token = "a" * 32
    with serve(create_app(harness, {"alice": token}, worker=False)) as base:
        env = {**os.environ, "VOICE_AGENT_URL": base, "VOICE_AGENT_TOKEN": token, "NO_PROXY": "127.0.0.1"}
        def cli(*args, stdin=None):
            return subprocess.run([sys.executable, "-m", "voice_agent.cli", *args], input=stdin,
                                  env=env, text=True, capture_output=True, check=True, timeout=15).stdout

        assert json.loads(cli("skills")) == ["brief"]
        output = cli("tui", "--session", sid, stdin="/skills\n/compact\n/exit\n")
        assert "> brief" in output and "compacted through message 2" in output
        assert "oversize" not in output
        args = ("compact", sid, "--revision", str(original["revision"]), "--command-id", "retry")
        state = json.loads(cli(*args))
        assert json.loads(cli(*args)) == state
        assert state["history"] == original["history"] and state["message"] == original["message"]
        assert len(json.dumps(context_messages(state))) < len(json.dumps(context_messages(original)))
        assert [e["kind"] for e in harness.events("alice", sid, original["sequence"])] == ["context_compacted"] * 2

    resumed = build_harness(tmp_path, config)
    try:
        resumed.model = Mock()
        resumed.model.respond.return_value = {"content": "Next answer"}
        resumed.turn("alice", sid, "Follow up", state["revision"], "next")
        resumed.dispatch_one()
        messages = resumed.model.respond.call_args.args[0]
        assert "Use short answers." in messages[0]["content"]
        assert "A confirmed result." in messages[1]["content"]
        assert original["message"] not in messages[1]["content"]
        assert messages[-1] == {"role": "user", "content": "Follow up"}
    finally:
        resumed.store.close()


def test_compaction_respects_ownership_running_steps_and_pending_approval(tmp_path, provider):
    endpoint, calls = provider
    config = tmp_path / "agent.json"
    config.write_text(json.dumps({"servers": {"work": {"url": endpoint, "tools": {"add_note": "confirm"}}}}))
    harness = build_harness(tmp_path, config)
    harness.model = Mock()
    harness.model.respond.return_value = {"content": "earlier " * 250}
    with TestClient(create_app(harness, {"alice": "a"*32, "bob": "b"*32}, worker=False)) as client:
        assert client.get("/skills").status_code == 401
        client.headers["Authorization"] = "Bearer " + "a"*32
        assert client.get("/skills").json() == []
        sid = harness.start("alice", "UTC", "s")["id"]
        path = f"/sessions/{sid}/compact"
        harness.turn("alice", sid, "Earlier request", 0, "first")
        assert client.post(path, json={"revision": 1, "command_id": "busy"}).status_code == 409
        harness.dispatch_one()
        harness.turn("alice", sid, '/tool work__add_note {"text":"keep"}', 1, "turn")
        harness.dispatch_one()
        proposal = harness.get("alice", sid)
        body = {"revision": proposal["revision"], "command_id": "compact"}
        assert client.post(path, json={**body, "revision": 0}).status_code == 409
        assert client.post(path, json=body, headers={"Authorization": "Bearer "+"b"*32}).status_code == 404
        state = client.post(path, json=body).json()
        assert state["compaction"]["through"] == 2
        assert context_messages(state)[-1] == proposal["history"][-1]
        assert state["pending"] == proposal["pending"] and state["status"] == "awaiting_approval"
        assert state["revision"] == proposal["revision"] and calls == []
