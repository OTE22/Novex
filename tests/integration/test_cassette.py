"""Recorded model replies replay a whole agent run without a model, and a changed request is caught."""
import json
from uuid import uuid4

import pytest

from voice_agent.infrastructure.llm.cassette import RecordingModel, ReplayModel, ReplayMismatch
from tests.integration.test_permission_modes import Scripted, editing_harness, set_mode

EDIT = ("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"})


def folder(path):
    path.mkdir()
    return path


def run(h, sid, text):
    h.turn("local", sid, text, h.get("local", sid)["revision"], uuid4().hex)
    while h.dispatch_one():
        pass
    return h.get("local", sid)


def test_a_recorded_run_replays_to_the_same_result_and_a_changed_request_stops(tmp_path):
    cassette = tmp_path / "run.json"
    first, sid, project = editing_harness(folder(tmp_path / "a"), RecordingModel(Scripted(EDIT), cassette))
    set_mode(first, sid, "accept-edits")
    recorded = run(first, sid, "rename the value")
    assert recorded["status"] == "done" and (project / "app.py").read_text() == "value = 'new'\n"
    document = json.loads(cassette.read_text())
    assert [c["request"]["steps"][-1][0] for c in document["calls"]] == ["user", "calls"]

    replay = ReplayModel(cassette)
    second, sid2, project2 = editing_harness(folder(tmp_path / "b"), replay)
    set_mode(second, sid2, "accept-edits")
    replayed = run(second, sid2, "rename the value")
    assert replay.finished and replayed["message"] == recorded["message"]
    assert (project2 / "app.py").read_text() == "value = 'new'\n"

    third, sid3, _ = editing_harness(folder(tmp_path / "c"), ReplayModel(cassette))
    third.turn("local", sid3, "something else", third.get("local", sid3)["revision"], uuid4().hex)
    third.dispatch_one()
    state = third.get("local", sid3)
    assert state["status"] == "failed"


def test_replay_reports_the_difference():
    cassette = {"version": 1, "model": "m", "calls": []}
    import tempfile, pathlib
    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "c.json"
        path.write_text(json.dumps(cassette))
        with pytest.raises(ReplayMismatch, match="only 0 model calls"):
            ReplayModel(path).respond([{"role": "user", "content": "hi"}], {})
