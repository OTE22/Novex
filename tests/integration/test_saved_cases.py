"""Ratings become tests: a turn saved with /case keeps its request, its files before the edit and its checks,
and `novex cases run` replays it against the current model in a throwaway copy."""
import time
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from voice_agent.domain import Conflict
from voice_agent.presentation.api import create_app
from voice_agent.presentation.cli.inspection import run_cases_command
from tests.integration.test_permission_modes import Scripted, editing_harness, set_mode

TOKEN = "c" * 32


def command(h, sid, text):
    return h.submit("local", sid, text, h.get("local", sid)["revision"], uuid4().hex)


def finished_edit(tmp_path, *calls):
    """A session whose last request edited app.py (after reading .env and notes.md) in accept-edits mode."""
    model = Scripted(*calls) if calls else Scripted(
        ("repo__read", {"path": "notes.md"}), ("repo__read", {"path": ".env"}),
        ("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"}))
    h, sid, project = editing_harness(tmp_path, model)
    (project / "notes.md").write_text("Use single quotes.\n")
    (project / ".env").write_text("API_KEY=secret\n")
    set_mode(h, sid, "accept-edits")
    h.turn("local", sid, "Rename old to new in app.py", h.get("local", sid)["revision"], uuid4().hex)
    while h.dispatch_one():
        pass
    assert h.get("local", sid)["status"] == "done"
    return h, sid, project


def unix(files):
    return {path: text.replace("\r\n", "\n") for path, text in files.items()}


def wait_for_run(h):
    for _ in range(400):
        status = h.case_runner.status()
        if not status["running"]:
            return status
        time.sleep(0.05)
    raise AssertionError("cases still running")


def test_a_bad_rating_suggests_a_case_and_the_case_keeps_the_files_before_the_edit(tmp_path):
    h, sid, project = finished_edit(tmp_path)
    rated = command(h, sid, "/rate bad verify")
    assert "/case save" in rated["learning_result"]["lines"][0]
    saved = command(h, sid, '/case save --contains "renamed"')
    result = saved["learning_result"]
    assert result["summary"].startswith("Saved test case case-") and result["command"] == "/case"
    assert any("Not copied" in line and ".env" in line for line in result["lines"])
    (row,) = h.store.eval_cases("local")
    case = row["case"]
    # The request, its files as they were before the edit, never the secret file, and checks from the rating.
    assert case["prompt"] == "Rename old to new in app.py"
    assert unix(case["files"]) == {"notes.md": "Use single quotes.\n", "app.py": "value = 'old'\n"}
    assert case["tools_include"] == ["repo__verify"] and case["contains"] == ["renamed"]
    assert case["mode"] == "accept-edits" and case["status"] == ["done", "awaiting_approval"]
    assert case["source"]["rating"] == "bad" and case["source"]["reason"] == "verify"
    assert (project / "app.py").read_text() == "value = 'new'\n"
    # Saving the same request again replaces the case rather than adding another.
    command(h, sid, "/case save --avoids repo__shell")
    (row,) = h.store.eval_cases("local")
    assert row["case"]["tools_exclude"] == ["repo__shell"] and "contains" not in row["case"]
    listed = command(h, sid, "/case")["learning_result"]
    assert listed["summary"] == "1 saved test case." and "not run yet" in listed["lines"][0]
    removed = command(h, sid, "/case remove " + case["id"])["learning_result"]
    assert removed["summary"] == f"Removed test case {case['id']}." and h.store.eval_cases("local") == []


def test_a_case_needs_a_check_a_finished_request_and_the_local_operator(tmp_path):
    h, sid, _ = finished_edit(tmp_path, ("repo__read", {"path": "app.py"}))
    with pytest.raises(ValueError, match="Say what a good answer does"):
        command(h, sid, "/case save")
    with pytest.raises(ValueError, match="Use /case save"):
        command(h, sid, "/case save --bogus x")
    with pytest.raises(Conflict, match="local Novex client"):
        h.submit("local", sid, "/case save --uses repo__read", h.get("local", sid)["revision"], uuid4().hex,
                 remote=True)
    other = h.start("other", "UTC", uuid4().hex)["id"]
    with pytest.raises(Conflict, match="local Novex client"):
        h.submit("other", other, "/case list", h.get("other", other)["revision"], uuid4().hex)
    command(h, sid, "/case save --uses repo__read")
    assert unix(h.store.eval_cases("local")[0]["case"]["files"]) == {"app.py": "value = 'old'\n"}
    assert h.store.eval_cases("other") == []


def test_running_saved_cases_replays_them_in_a_copy_and_reports_what_broke(tmp_path):
    h, sid, project = finished_edit(tmp_path, ("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"}))
    command(h, sid, "/case save --uses repo__edit --avoids repo__shell")
    h.model = Scripted(("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"}))
    first = h.case_runner.start("local")
    assert first["running"] and first["total"] == 1
    with pytest.raises(Conflict, match="already running"):
        h.case_runner.start("local")
    status = wait_for_run(h)
    (case_id,) = status["passed"]
    assert status["failed"] == [] and status["error"] is None
    result = h.store.eval_cases("local")[0]["result"]
    assert result["passed"] and result["tool_calls"] == ["repo__edit"]
    # The run edited only its copy.
    assert (project / "app.py").read_text() == "value = 'new'\n"
    # A model that no longer makes the edit breaks the case, and the run says so.
    h.model = Scripted()
    h.case_runner.start("local")
    status = wait_for_run(h)
    assert status["failed"] == [case_id] and status["broke"] == [case_id]
    assert h.store.eval_cases("local")[0]["result"]["checks"]["tools_include"] is False
    h.model = Scripted(("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"}))
    h.case_runner.start("local")
    assert wait_for_run(h)["fixed"] == [case_id]


def test_the_cases_api_is_for_the_local_operator_and_the_command_prints_results(tmp_path, capsys):
    h, sid, _ = finished_edit(tmp_path, ("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"}))
    with TestClient(create_app(h, {"local": TOKEN, "other": "o" * 32}, worker=False)) as client:
        local = {"Authorization": "Bearer " + TOKEN}
        assert client.get("/cases", headers={"Authorization": "Bearer " + "o" * 32}).status_code == 403
        assert client.post("/cases/run", headers=local).status_code == 409
        command(h, sid, "/case save --uses repo__edit")
        listed = client.get("/cases", headers=local).json()
        (row,) = listed["cases"]
        assert row["files"] == ["app.py"] and row["checks"]["tools_include"] == ["repo__edit"] and row["result"] is None
        assert listed["run"] == {"running": False}

        def request(path, body=None, method=None):
            response = client.request(method or ("POST" if body is not None else "GET"), path, headers=local,
                                      json=body)
            assert response.status_code < 400, response.text
            return response.json()

        h.model = Scripted()
        with pytest.raises(SystemExit):
            run_cases_command(request, "run", wait=0.05)
        out = capsys.readouterr().out
        assert "0 passed, 1 failed." in out and "FAILED" in out and "failed: tools_include" in out
        run_cases_command(request, "remove", row["id"])
        run_cases_command(request, "list")
        assert "No saved test cases" in capsys.readouterr().out
        assert client.delete("/cases/" + row["id"], headers=local).status_code == 404
