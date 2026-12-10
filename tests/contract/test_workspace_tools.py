"""Exercise workspace ownership, MCP grants, durable files and real Bash guest execution."""
import asyncio
from functools import partial
import json
import os

import pytest

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.infrastructure.sandbox.docker_sandbox import oci_bash
from voice_agent.infrastructure.sandbox.server import SandboxJobs, create_worker
from voice_agent.infrastructure.sandbox.workspace import AgentWorkspace


def test_workspace_files_revisions_and_sessions(tmp_path):
    db = tmp_path / "workspaces.db"
    async def changed_guest(command, snapshot):
        workspace.write("a"*64, "race.txt", "newer change")
        return {"snapshot":snapshot, "output":"", "exit_code":0, "truncated":False}
    workspace = AgentWorkspace(db, changed_guest)
    actor, other = "a"*64, "b"*64
    with pytest.raises(ValueError, match="session_workspace"):
        workspace.pwd(None)
    assert workspace.pwd(actor) == {"cwd":"/work"}
    workspace.write(actor, "note.txt", "hello world")
    with pytest.raises(ValueError, match="exists"):
        workspace.write(actor, "note.txt", "replacement")
    workspace.write(actor, "note.txt", "Novex", find="world")
    assert workspace.read(actor, "note.txt", 6, 3) == {"text":"Nov", "next_offset":9}
    assert AgentWorkspace(db, changed_guest).read(actor, "note.txt")["text"] == "hello Novex"
    with pytest.raises(ValueError, match="exactly once"):
        workspace.write(actor, "note.txt", "", find="missing")
    workspace.write(actor, "overlap", "aaa")
    with pytest.raises(ValueError, match="exactly once"):
        workspace.write(actor, "overlap", "x", find="aa")
    assert workspace.ls(other) == {"path":"/work","entries":[]}
    for name in ("../outside", "/tmp/result", "/work/../../other"):
        with pytest.raises(ValueError, match="outside"):
            workspace.write(actor, name, "blocked")
    with pytest.raises(ValueError, match="concurrently"):
        asyncio.run(workspace.bash(actor,"echo hello"))
    assert workspace.read(actor, "race.txt")["text"] == "newer change"


def test_model_finds_workspace_tools_and_executes_approved_write(tmp_path):
    workspace = AgentWorkspace(tmp_path/"work.db", None)
    worker = create_worker(SandboxJobs(None), workspace=workspace)
    with serve(worker.streamable_http_app()) as endpoint:
        config = tmp_path/"agent.json"
        # The worker's destructive annotation enforces approval even with an incorrect read grant.
        config.write_text(json.dumps({"servers":{"worker":{"url":endpoint+"/mcp","session_workspace":True,
                                     "tools":{name:"read" for name in ("bash","edit","write","cd","pwd","ls","read","diagnostics")}}}}))
        harness = build_harness(tmp_path,config)
        class Model:
            """Requests a workspace edit from a natural-language turn."""
            def respond(self, messages, tools, on_text=None):
                if messages[-1]["role"] == "tool":
                    return {"content":"Saved the note."}
                assert tools["worker__write"].policy == tools["worker__bash"].policy == "confirm"
                assert tools["worker__ls"].policy == "read"
                assert tools["worker__diagnostics"].policy == "read"
                assert set(tools["worker__write"].schema["properties"]) == {"path","text","overwrite"}
                return {"tool_calls":[{"function":{"name":"worker__write",
                                        "arguments":json.dumps({"path":"note","text":"hello"})}}]}
        harness.model = Model()
        try:
            sid = harness.start("alice","UTC","start")["id"]
            harness.turn("alice",sid,"Save hello in a note",0,"turn")
            assert harness.dispatch_one()
            proposal = harness.get("alice",sid)
            assert proposal["status"] == "awaiting_approval"
            scope = harness.registry.for_session("alice",sid).workspace_scope
            assert not workspace.ls(scope)["entries"]
            harness.decide("alice",sid,"approve",proposal["revision"],"ok")
            assert harness.dispatch_one() and harness.dispatch_one()
            assert harness.get("alice",sid)["message"] == "Saved the note."
            assert workspace.read(scope,"note")["text"] == "hello"
            workspace.write(scope, "broken.py", "if True\n    pass")
            harness.turn("alice",sid,'/tool worker__diagnostics {"path":"broken.py"}',
                         harness.get("alice",sid)["revision"],"check-syntax")
            assert harness.dispatch_one() and harness.dispatch_one()
            report = json.loads(harness.get("alice",sid)["message"])
            assert report["status"] == "errors" and report["diagnostics"][0]["line"] == 1
            assert not workspace.ls(harness.registry.for_session("bob",sid).workspace_scope)["entries"]
            second = harness.start("alice","UTC","second")["id"]
            harness.turn("alice",second,"/tool worker__ls {}",0,"list")
            assert harness.dispatch_one() and harness.dispatch_one()
            assert json.loads(harness.get("alice",second)["message"])["entries"] == []
        finally:
            harness.store.close()


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_DOCKER_IMAGE"), reason="requires a Docker image with Bash and Python")
def test_real_bash_pipelines_files_and_persistent_cwd(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_AGENT_BASH_IMAGE", os.environ["HARNESS_TEST_DOCKER_IMAGE"])
    workspace = AgentWorkspace(tmp_path/"work.db", partial(oci_bash,"docker"))
    scope = "a"*64
    async def exercise():
        first = await workspace.bash(scope, "mkdir src && printf '%s\\n' red blue | sort > src/colors")
        assert first["committed"] and first["exit_code"] == 0, first
        workspace.cd(scope,"src")
        assert workspace.read(scope,"colors")["text"] == "blue\nred\n"
        workspace.write(scope,"colors","green",find="blue")
        result = await workspace.bash(scope, "pwd; ls; [[ -f colors ]] && cat colors; exit 7")
        assert result["output"] == "/work/src\ncolors\ngreen\nred\n" and result["exit_code"] == 7
        assert workspace.pwd(scope) == {"cwd":"/work/src"}
        bad = await workspace.bash(scope,"ln -s /etc/passwd escape")
        assert not bad["committed"] and workspace.ls(scope)["entries"] == [{"name":"colors","type":"file"}]
    asyncio.run(exercise())
