"""Approved edits keep the previous file version, so /rewind can restore it, safely and exactly once."""
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from voice_agent.domain import Conflict
from voice_agent.presentation.api import create_app
from tests.integration.test_permission_modes import Scripted, editing_harness, set_mode, turn


def run(h):
    while h.dispatch_one():
        pass


def edited(tmp_path):
    model = Scripted(("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"}),
                     ("repo__write", {"path": "docs/notes.md", "text": "# Notes\n"}))
    h, sid, project = editing_harness(tmp_path, model)
    set_mode(h, sid, "accept-edits")
    turn(h, sid, "rename the value and add notes")
    run(h)
    return h, sid, project, model


def test_rewind_restores_edits_and_removes_created_files(tmp_path):
    h, sid, project, model = edited(tmp_path)
    assert (project / "app.py").read_text() == "value = 'new'\n" and (project / "docs/notes.md").exists()
    # Requests are numbered by the session's user messages; sharing the folder was request 1.
    assert h.checkpoint_turns("local", sid) == [{"turn": 2, "prompt": "rename the value and add notes", "files": [
        {"path": "app.py", "change": "modified"}, {"path": "docs/notes.md", "change": "created"}]}]
    state = h.get("local", sid)
    key = uuid4().hex
    after = h.rewind("local", sid, 2, state["revision"], key)
    assert (project / "app.py").read_text() == "value = 'old'\n" and not (project / "docs/notes.md").exists()
    assert after["revision"] == state["revision"] + 1 and after["checkpoints"] == []
    assert "Rewound 2 file(s)" in after["history"][-1]["content"]
    # A retried command writes nothing again, even if the files changed meanwhile.
    (project / "app.py").write_text("value = 'mine'\n")
    assert h.rewind("local", sid, 2, state["revision"], key)["revision"] == after["revision"]
    assert (project / "app.py").read_text() == "value = 'mine'\n"


def test_rewind_refuses_files_changed_since_and_stale_or_busy_sessions(tmp_path):
    h, sid, project, _ = edited(tmp_path)
    state = h.get("local", sid)
    with pytest.raises(Conflict):
        h.rewind("local", sid, 2, state["revision"] - 1, uuid4().hex)
    (project / "app.py").write_text("value = 'changed by the user'\n")
    with pytest.raises(Conflict, match="app.py"):
        h.rewind("local", sid, 2, state["revision"], uuid4().hex)
    # Nothing was restored, not even the untouched created file.
    assert (project / "docs/notes.md").exists()
    with pytest.raises(ValueError, match="No file edits"):
        h.rewind("local", sid, 3, state["revision"], uuid4().hex)
    (project / "app.py").write_text("value = 'new'\n")
    turn(h, sid, "another request")
    with pytest.raises(Conflict, match="Wait"):
        h.rewind("local", sid, 2, h.get("local", sid)["revision"], uuid4().hex)
    with pytest.raises(ValueError):
        h.rewind("other", sid, 1, 0, uuid4().hex)


def test_checkpoints_over_http_and_cleanup_on_delete(tmp_path):
    h, sid, project, _ = edited(tmp_path)
    folder = h.checkpoints.root / sid
    assert any(folder.iterdir())
    auth = {"Authorization": "Bearer " + "l" * 32}
    with TestClient(create_app(h, {"local": "l" * 32}, worker=False)) as client:
        assert client.get(f"/sessions/{sid}/checkpoints", headers=auth).json()[0]["turn"] == 2
        revision = h.get("local", sid)["revision"]
        assert client.post(f"/sessions/{sid}/rewind", headers=auth,
                           json={"turn": 2, "revision": revision - 1, "command_id": "r0"}).status_code == 409
        ok = client.post(f"/sessions/{sid}/rewind", headers=auth, json={"turn": 2, "revision": revision, "command_id": "r1"})
        assert ok.status_code == 200 and (project / "app.py").read_text() == "value = 'old'\n"
        state = h.get("local", sid)
        client.post(f"/sessions/{sid}/manage", headers=auth,
                    json={"action": "delete", "value": "", "revision": state["revision"], "command_id": "d"})
    assert not folder.exists()


def test_refused_edits_and_shell_commands_leave_no_checkpoint(tmp_path):
    model = Scripted(("repo__edit", {"path": "app.py", "old_text": "absent", "new_text": "x"}),
                     ("repo__shell", {"command": "git --version"}))
    h, sid, _ = editing_harness(tmp_path, model)
    set_mode(h, sid, "auto")
    turn(h, sid, "try")
    run(h)
    assert h.checkpoint_turns("local", sid) == []
