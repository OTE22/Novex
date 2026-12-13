"""Approval-gated local writes, edits and commands inside the folder shared with a chat."""
import json
import os
import subprocess
from time import monotonic
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from voice_agent.bootstrap import build_harness
from voice_agent.config import AgentConfig
from voice_agent.infrastructure.chat_edits import EditableChatFileRegistry
from voice_agent.infrastructure.chat_files import select_path
from voice_agent.presentation.api import create_app


def editor(root):
    registry = EditableChatFileRegistry(None, select_path(str(root)))
    return lambda name, **arguments: registry.invoke(registry.tools[name], arguments)


def test_write_and_edit_stay_inside_the_selection(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    call = editor(root)
    assert call("repo__write", path="src/new/app.py", text="x = 1\n") == {
        "path": "src/new/app.py", "written": True, "bytes": 6}
    assert (root / "src/new/app.py").read_text() == "x = 1\n"
    refused = call("repo__write", path="src/new/app.py", text="lost")
    assert refused["changed"] is False and (root / "src/new/app.py").read_text() == "x = 1\n"
    assert call("repo__write", path="src/new/app.py", text="x = 1\ny = 1\n", overwrite=True)["written"]
    assert call("repo__edit", path="src/new/app.py", old_text="x = 1", new_text="x = 2")["replacements"] == 1
    ambiguous = call("repo__edit", path="src/new/app.py", old_text=" = ", new_text=" := ")
    assert "2 times" in ambiguous["error"]
    assert call("repo__edit", path="src/new/app.py", old_text=" = ", new_text=" == ", replace_all=True)["replacements"] == 2
    assert (root / "src/new/app.py").read_bytes() == b"x == 2\ny == 1\n"
    assert "not found" in call("repo__edit", path="src/new/app.py", old_text="absent", new_text="")["error"]
    (root / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")
    assert call("repo__edit", path="crlf.txt", old_text="one\ntwo", new_text="1\n2")["edited"]
    assert (root / "crlf.txt").read_bytes() == b"1\r\n2\r\n"

    outside = tmp_path / "outside.txt"
    outside.write_text("keep")
    for path in ("../outside.txt", str(outside), "..\\escape.txt", "a/../../escape.txt"):
        assert call("repo__write", path=path, text="x", overwrite=True)["changed"] is False
    assert outside.read_text() == "keep" and not (tmp_path / "escape.txt").exists()
    (root / "binary").write_bytes(b"a\0b")
    assert call("repo__edit", path="binary", old_text="a", new_text="b")["changed"] is False


def test_links_cannot_redirect_writes(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = root / "linked"
    if os.name == "nt":
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(elsewhere)], capture_output=True)
        if made.returncode:
            pytest.skip("Junction creation is unavailable.")
    else:
        link.symlink_to(elsewhere, target_is_directory=True)
    call = editor(root)
    assert call("repo__write", path="linked/file.txt", text="x")["changed"] is False
    assert call("repo__write", path="linked/deeper/file.txt", text="x")["changed"] is False
    assert list(elsewhere.iterdir()) == []


def test_single_file_selection_edits_only_that_file(tmp_path):
    source = tmp_path / "one.txt"
    source.write_text("alpha")
    registry = EditableChatFileRegistry(None, select_path(str(source)))
    assert set(registry.tools) == {"repo__read", "repo__write", "repo__edit"}
    assert registry.invoke(registry.tools["repo__edit"], {"path": ".", "old_text": "alpha", "new_text": "beta"})["edited"]
    assert source.read_text() == "beta"
    assert registry.invoke(registry.tools["repo__write"], {"path": "other.txt", "text": "x"})["changed"] is False


def test_shell_runs_in_the_folder_without_service_secrets(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    (root / "marker.txt").write_text("found")
    monkeypatch.setenv("VOICE_AGENT_TOKEN", "service-secret")
    monkeypatch.setenv("NOVEX_PLAIN", "visible")
    call = editor(root)
    if os.name == "nt":
        listing = "Get-Content marker.txt; $env:NOVEX_PLAIN; \"[$env:VOICE_AGENT_TOKEN]\"; exit 3"
        sleep = "Start-Sleep -Seconds 30"
        noisy = "1..4000 | ForEach-Object { 'line ' + $_ }"
    else:
        listing = 'cat marker.txt; echo "$NOVEX_PLAIN"; echo "[$VOICE_AGENT_TOKEN]"; exit 3'
        sleep = "sleep 30"
        noisy = "for i in $(seq 1 4000); do echo line $i; done"
    result = call("repo__shell", command=listing)
    assert result["exit_code"] == 3 and not result["timed_out"]
    assert "found" in result["output"] and "visible" in result["output"] and "[]" in result["output"]
    assert "service-secret" not in result["output"]
    started = monotonic()
    stopped = call("repo__shell", command=sleep, timeout_seconds=2)
    assert stopped["timed_out"] and monotonic() - started < 20
    bounded = call("repo__shell", command=noisy)["output"]
    assert "line 1" in bounded and "line 4000" in bounded and "middle omitted" in bounded and len(bounded) < 6200


def test_edits_wait_for_revision_bound_approval_over_http(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_AGENT_VIEWER_TOKEN", "v" * 32)
    config = tmp_path / "profile.json"
    config.write_text('{"chat_file_browsing":true,"chat_file_editing":true}')
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("print('old')\n")
    h = build_harness(tmp_path / "data", config)
    with TestClient(create_app(h, {"local": "l" * 32}, worker=False)) as client:
        client.headers["Authorization"] = "Bearer " + "l" * 32
        sid = client.post("/sessions", json={"command_id": "s", "timezone": "UTC"}).json()["id"]
        path = "/sessions/" + sid + "/turns"
        def send(text):
            return client.post(path, json={"command_id": uuid4().hex, "text": text, "revision": h.get("local", sid)["revision"]})
        shared = send(f'/repo "{project}"').json()
        assert "approved edits and commands" in shared["message"]
        catalog = {t["name"]: t["policy"] for t in client.get("/tools", params={"session": sid}).json()}
        assert catalog == {"repo__ls": "read", "repo__read": "read", "repo__write": "confirm",
                           "repo__edit": "confirm", "repo__shell": "confirm", "wiki__search": "read",
                           "wiki__read": "read", "wiki__links": "read", "wiki__lint": "read",
                           "wiki__propose": "confirm", "wiki__promote": "confirm"}
        arguments = {"path": "app.py", "old_text": "old", "new_text": "new"}
        assert send("/tool repo__edit " + json.dumps(arguments)).is_success
        assert h.dispatch_one()
        pending = h.get("local", sid)
        assert pending["status"] == "awaiting_approval" and not h.dispatch_one()
        assert (project / "app.py").read_text() == "print('old')\n"
        stale = {"command_id": "stale", "action": "approve", "revision": pending["revision"] - 1}
        assert client.post(f"/sessions/{sid}/decisions", json=stale).status_code == 409
        approve = {"command_id": "ok", "action": "approve", "revision": pending["revision"]}
        assert client.post(f"/sessions/{sid}/decisions", json=approve).is_success
        assert h.dispatch_one()
        assert (project / "app.py").read_text() == "print('new')\n"
        assert json.loads(h.get("local", sid)["message"])["replacements"] == 1


def test_invalid_model_arguments_return_to_the_model_for_correction(tmp_path):
    config = tmp_path / "profile.json"
    config.write_text('{"chat_file_browsing":true,"chat_file_editing":true}')
    project = tmp_path / "project"
    project.mkdir()
    h = build_harness(tmp_path / "data", config)
    def call(name, arguments):
        return {"tool_calls": [{"id": uuid4().hex, "type": "function",
                                "function": {"name": name, "arguments": json.dumps(arguments)}}]}
    replies = [call("repo__write", {"path": "README.md", "content": "Created by OTE22"}),
               call("repo__write", {"path": "README.md", "text": "Created by OTE22\n"}),
               {"content": "Added the line."}]
    seen = []
    class Model:
        def respond(self, messages, tools, on_text=None):
            seen.append(messages)
            return replies.pop(0)
    h.model = Model()
    sid = h.start("local", "UTC", "s")["id"]
    h.share_repository("local", sid, str(project), 0, "share")
    h.turn("local", sid, "add my name to the readme", h.get("local", sid)["revision"], "t")
    assert h.dispatch_one()
    state = h.get("local", sid)
    assert state["status"] == "queued" and state["steps"] == 1
    error = json.loads(state["history"][-1]["content"])["error"]
    assert "Allowed arguments: path, text, overwrite" in error and "Required: path, text" in error
    assert h.dispatch_one() and h.get("local", sid)["status"] == "awaiting_approval"
    assert "Allowed arguments" in json.dumps(seen[1])
    state = h.get("local", sid)
    h.decide("local", sid, "approve", state["revision"], "ok")
    assert h.dispatch_one() and h.dispatch_one()
    assert (project / "README.md").read_text() == "Created by OTE22\n"
    assert h.get("local", sid)["message"] == "Added the line."


def test_editing_requires_browsing():
    with pytest.raises(ValueError):
        AgentConfig(chat_file_editing=True)
