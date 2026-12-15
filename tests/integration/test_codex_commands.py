"""Exercise command parity through authenticated APIs, the real CLI, and local workspace actions."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app
from voice_agent.presentation.cli.sandbox_jobs import job_turn, recorded_jobs
from voice_agent.presentation.cli.workspace import TerminalWorkspace, apply_response, working_diff


def test_controls_replay_fork_archive_and_purge(tmp_path):
    harness = build_harness(tmp_path)
    headers = {"Authorization": "Bearer " + "a"*32}
    with TestClient(create_app(harness, {"alice": "a"*32, "bob": "b"*32}, worker=False), headers=headers) as client:
        start = {"timezone": "UTC", "command_id": "original"}
        sid = client.post("/sessions", json=start).json()["id"]
        path = "/sessions/" + sid
        def control(action, key, revision, value="", base=path):
            return client.post(base + "/manage", json={"action": action, "value": value, "command_id": key, "revision": revision})
        assert control("rename", "rename", 0, "Notes").json()["name"] == "Notes"
        assert control("rename", "rename", 0, "Other").status_code == 409
        goal = control("goal", "goal", 1, "Write concise notes").json()
        plan = control("plan", "plan", 2, "Draft a plan").json()
        assert goal["goal"]["text"] == "Write concise notes" and plan["plan_mode"]
        assert control("fork", "early", plan["revision"]).status_code == 409
        harness.model = Mock()
        harness.model.respond.return_value = {"content": "First, gather notes."}
        assert harness.dispatch_one()
        messages, tools, _ = harness.model.respond.call_args.args
        assert tools == {} and "Do not change anything" in messages[0]["content"]
        assert any("Write concise notes" in m["content"] for m in messages)
        assert control("archive", "stale", 0).status_code == 409
        rev = plan["revision"]
        payload = {"action": "fork", "revision": rev, "command_id": "branch"}
        assert client.post(path+"/manage", json=payload, headers={"Authorization": "Bearer "+"b"*32}).status_code == 404
        branch = control("fork", "branch", rev).json()
        assert control("fork", "branch", rev).json() == branch
        assert branch["id"] != sid and branch["history"] == client.get(path).json()["history"]
        assert branch["inherited_messages"] == len(branch["history"])
        assert branch["status"] == "ready" and not branch["pending"] and branch["revision"] == 0
        assert control("delete", "parent", rev).status_code == 409
        assert control("archive", "archive", rev).json()["archived"]
        assert [s["id"] for s in client.get("/sessions").json()] == [branch["id"]]
        assert [s["id"] for s in client.get("/sessions?archived=true").json()] == [sid]
        assert client.post(path+"/turns", json={"revision":rev+1,"command_id":"late","text":"no"}).status_code == 409
        assert not control("unarchive", "restore", rev+1).json()["archived"]
        child_path = "/sessions/" + branch["id"]
        assert control("delete", "del-child", 0, base=child_path).json()["status"] == "deleted"
        receipt = control("delete", "del-parent", rev+2).json()
        assert control("delete", "del-parent", rev+2).json() == receipt
        assert client.get(path).status_code == client.get(path+"/events").status_code == 404
        assert client.post("/sessions", json=start).status_code == 409


def test_real_cli_and_terminal_controls(tmp_path):
    harness = build_harness(tmp_path)
    harness.model = Mock()
    harness.model.respond.return_value = {"content": "fixture answer"}
    with serve(create_app(harness, {"alice":"a"*32})) as base:
        env = {**os.environ, "VOICE_AGENT_TOKEN":"a"*32, "VOICE_AGENT_URL":base, "NO_PROXY":"127.0.0.1",
               "VOICE_AGENT_CLIENT_DATA":str(tmp_path/"client")}
        def cli(*args, stdin=None):
            return subprocess.run([sys.executable,"-m","voice_agent.cli",*args], input=stdin, capture_output=True,
                                  env=env, cwd=tmp_path, text=True, check=True, timeout=20).stdout
        result = json.loads(cli("exec", "Summarize", "--command-id", "same"))
        assert result["status"] == "done" and result["message"] == "fixture answer"
        assert json.loads(cli("exec", "Summarize", "--command-id", "same"))["id"] == result["id"]
        renamed = subprocess.run([sys.executable, "-m", "voice_agent.cli", "e", "Summarize"], capture_output=True,
                                 env=env, cwd=tmp_path, text=True, timeout=20)
        assert renamed.returncode and "novex e is now novex exec" in renamed.stderr
        assert harness.model.respond.call_count == 1
        assert json.loads(cli("doctor"))["ready"]["status"] == "ready"
        commands = ["/help codex", "/rename Meeting", "/tools verbose", "/permissions read-only", "/goal Ship notes", "/goal",
                    "/memory set language Arabic", "/memory", "/memory forget language", "/recap", "/subagents",
                    "/init", "/export summary.md", "/export summary.md", "/diagnostics report.json", "/stats",
                    "/presets save brief Explain briefly", "/presets", "/fork", "/sessions", "/exit"]
        out = cli("resume", result["id"], stdin="\n".join(commands)+"\n")
        assert "Ship notes" in out and "Arabic" in out and "Explain briefly" in out and "Meeting" in out
        assert "Deferred integrations" in out and "/setup-default-sandbox" in out
        assert (tmp_path/"AGENTS.md").exists()
        assert "fixture answer" in (tmp_path/"summary.md").read_text()
        assert "fixture answer" not in (tmp_path/"report.json").read_text()
        assert len(json.loads(cli("list"))) == 2 and harness.store.notes("alice") == {}
        old = harness.get("alice", result["id"])
        for operation in ("fork", "resume"):
            later = json.loads(cli("exec", operation, old["id"], "Next question", "--revision", str(old["revision"])))
            assert later["status"] == "done" and len(later["history"]) == len(old["history"]) + 2
            assert (later["id"] == old["id"]) == (operation == "resume")
        # A stable run key recovers the original result even after other clients have continued.
        assert json.loads(cli("exec", "Summarize", "--command-id", "same")) == result


def test_workspace_and_sandbox_commands(tmp_path):
    workspace = TerminalWorkspace()
    workspace.change("source", tmp_path)
    workspace.write_new("source","note.txt","evidence")
    with pytest.raises(FileExistsError):
        workspace.write_new("source","note.txt","overwrite")
    workspace.mention("source","note.txt")
    assert "evidence" in workspace.compose("source","summarize")
    assert workspace.compose("other","summarize") == "summarize"
    with pytest.raises(ValueError):
        workspace.mention("source", str(Path(__file__).resolve()))
    subprocess.run(["git","init","-q"],cwd=tmp_path,check=True)
    assert "note.txt" in working_diff(tmp_path)
    patch = "diff --git a/result.txt b/result.txt\nnew file mode 100644\n--- /dev/null\n+++ b/result.txt\n@@ -0,0 +1 @@\n+value\n"
    state = {"history": [{"role": "assistant", "content": "```diff\n" + patch + "```"}]}
    apply_response(tmp_path, state, True)
    assert not (tmp_path/"result.txt").exists()
    apply_response(tmp_path, state, False)
    assert (tmp_path/"result.txt").read_text().strip() == "value"
    history = [{"role":"assistant","tool_calls":[{"id":"call","function":{"name":"lab__start_python"}}]},
               {"role":"tool","tool_call_id":"call","content":json.dumps({"job_id":"abc"})}]
    jobs = recorded_jobs({"history": history})
    assert recorded_jobs({"history": history, "inherited_messages": len(history)}) == {}
    assert job_turn(jobs,"abc",cancel=True,tools=[{"name":"lab__cancel_job","policy":"confirm"}]).startswith("/tool lab__cancel_job")
    with pytest.raises(ValueError):
        job_turn(jobs,"abc",cancel=True,tools=[{"name":"lab__cancel_job","policy":"read"}])


def test_read_only_session_and_plan_block_direct_writes(tmp_path, provider):
    endpoint, calls = provider
    config = tmp_path / "agent.json"
    config.write_text(json.dumps({"servers": {"notes": {"url": endpoint, "tools": {"add_note":"confirm"}}}}))
    harness = build_harness(tmp_path, config)
    try:
        session = harness.start("alice","UTC","start")
        for mode, value in (("permissions","read-only"), ("plan","on")):
            session = harness.manage("alice",session["id"],mode,value,session["revision"],mode)
            harness.turn("alice",session["id"],'/tool notes__add_note {"text":"test"}',session["revision"],mode+"-turn")
            assert harness.dispatch_one()
            session = harness.get("alice",session["id"])
            assert session["status"] == "failed" and session["pending"] is None
        assert calls == []
    finally:
        harness.store.close()


def test_optional_editor_executes_configured_binding(tmp_path, monkeypatch):
    pytest.importorskip("prompt_toolkit")
    from prompt_toolkit import PromptSession
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from voice_agent.presentation.cli.editor import bindings_for, editor_command
    monkeypatch.setenv("VOICE_AGENT_CLIENT_DATA", str(tmp_path))
    assert editor_command("/vim","on") == "Vim mode on"
    mapping = editor_command("/keymap","bind c-g /cost")
    with create_pipe_input() as stream:
        session = PromptSession(input=stream, output=DummyOutput(), key_bindings=bindings_for(mapping), vi_mode=True)
        stream.send_text("\x07")
        assert session.prompt() == "/cost"
    assert editor_command("/keymap","unbind c-g") == {}
