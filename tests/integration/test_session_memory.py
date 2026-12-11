"""Session memory through the real harness and HTTP API: summaries, the memory file and project instructions."""
import json
from uuid import uuid4

from fastapi.testclient import TestClient

from voice_agent.application.harness.compaction import SUMMARY_PROMPT
from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app


class Model:
    """Answers turns and writes summaries; can be told to fail the summary call."""

    def __init__(self, fail_summary=False):
        self.fail_summary = fail_summary
        self.turns, self.summaries = [], []

    def respond(self, messages, tools, on_text=None, on_progress=None):
        if messages[0]["content"] == SUMMARY_PROMPT:
            self.summaries.append(messages)
            if self.fail_summary:
                raise RuntimeError("provider down")
            return {"content": f"## Goal\nSummary {len(self.summaries)}.", "usage": {"prompt_tokens": 400, "completion_tokens": 30}}
        self.turns.append(messages)
        return {"content": "Done.", "usage": {"prompt_tokens": 1000, "completion_tokens": 10}}


def build(tmp_path, model, **profile):
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    config = tmp_path / "profile.json"
    config.write_text(json.dumps({"context_characters": 8000, "chat_file_browsing": True,
                                  "workspace_folder": "project", **profile}))
    harness = build_harness(tmp_path / "data", config)
    harness.model = model
    return harness, project


def ask(harness, sid, text):
    harness.submit("local", sid, text, harness.get("local", sid)["revision"], uuid4().hex)
    assert harness.dispatch_one()
    return harness.get("local", sid)


def test_auto_compaction_writes_a_summary_and_the_session_memory_file(tmp_path):
    model = Model()
    harness, _ = build(tmp_path, model)
    sid = harness.start("local", "UTC", "s")["id"]
    for index in range(5):
        state = ask(harness, sid, f"question {index} " + "x" * 1900)
    checkpoint = state["compaction"]
    assert checkpoint["auto"] and checkpoint["summary"].startswith("## Goal") and model.summaries
    # The next model call carried the summary, not the removed messages.
    assert any("Summary of the earlier conversation" in json.dumps(call) for call in model.turns)
    # The summary call is counted in usage, but the gauge still reads the last answering call.
    assert state["usage"]["calls"] == len(model.turns) + len(model.summaries)
    assert state["last_call"]["input"] == 1000
    memory_file = tmp_path / "data" / "sessions" / f"{sid}.md"
    text = memory_file.read_text(encoding="utf-8")
    assert text.startswith(f"# Session {sid}") and "## Goal" in text and "Shared folder:" in text


def test_a_failed_summary_falls_back_to_excerpts(tmp_path):
    model = Model(fail_summary=True)
    harness, _ = build(tmp_path, model)
    sid = harness.start("local", "UTC", "s")["id"]
    for index in range(5):
        state = ask(harness, sid, f"question {index} " + "x" * 1900)
    assert state["status"] == "done" and state["compaction"]["auto"] and "summary" not in state["compaction"]
    assert any("Earlier conversation excerpts" in json.dumps(call) for call in model.turns)


def test_manual_compact_is_idempotent_and_the_memory_endpoint_reports_it(tmp_path):
    model = Model()
    harness, project = build(tmp_path, model, context_characters=200000)
    (project / "AGENTS.md").write_text("Always run uv run pytest.", encoding="utf-8")
    token = "m" * 32
    with TestClient(create_app(harness, {"local": token}, worker=False)) as client:
        client.headers["Authorization"] = "Bearer " + token
        sid = client.post("/sessions", json={"command_id": "start", "timezone": "UTC"}).json()["id"]
        for index in range(3):
            ask(harness, sid, f"question {index} " + "x" * 500)
        revision = harness.get("local", sid)["revision"]
        body = {"command_id": "compact-1", "revision": revision}
        first = client.post(f"/sessions/{sid}/compact", json=body).json()
        assert first["compaction"]["summary"] == "## Goal\nSummary 1." and len(model.summaries) == 1
        # A retried command returns the same result without another model call.
        assert client.post(f"/sessions/{sid}/compact", json=body).json()["compaction"] == first["compaction"]
        assert len(model.summaries) == 1
        # Compaction does not change the revision; a second request has nothing new to summarize.
        again = client.post(f"/sessions/{sid}/compact", json={"command_id": "again", "revision": revision}).json()
        assert again["compaction"] == first["compaction"] and len(model.summaries) == 1
        assert client.post(f"/sessions/{sid}/compact", json={"command_id": "stale", "revision": revision - 1}).status_code == 409
        assert first["context"]["source"] == "characters" and first["context"]["prompt_tokens"] is None
        memory = client.get(f"/sessions/{sid}/memory").json()
        assert memory["summary"] == "## Goal\nSummary 1." and memory["compactions"] == 1
        assert memory["instructions"] == ["AGENTS.md"] and memory["file"].endswith(f"{sid}.md")
        file = tmp_path / "data" / "sessions" / f"{sid}.md"
        assert file.exists()
        current = harness.get("local", sid)
        assert client.post(f"/sessions/{sid}/manage", json={"command_id": "del", "revision": current["revision"],
                                                             "action": "delete"}).is_success
        assert not file.exists()


def test_project_instructions_are_reread_before_every_model_call(tmp_path):
    model = Model()
    harness, project = build(tmp_path, model, context_characters=200000)
    sid = harness.start("local", "UTC", "s")["id"]
    ask(harness, sid, "first")
    assert "Project instructions" not in model.turns[-1][0]["content"]
    (project / "AGENTS.md").write_text("Use tabs.", encoding="utf-8")
    ask(harness, sid, "second")
    assert "Project instructions from AGENTS.md" in model.turns[-1][0]["content"]
    assert "Use tabs." in model.turns[-1][0]["content"]
    (project / "AGENTS.md").write_text("Use spaces.", encoding="utf-8")
    ask(harness, sid, "third")
    assert "Use spaces." in model.turns[-1][0]["content"] and "Use tabs." not in model.turns[-1][0]["content"]
    # Sessions without the shared folder never see the files.
    other = harness.start("evaluation", "UTC", "e")["id"]
    harness.turn("evaluation", other, "hello", 0, "x")
    assert harness.dispatch_one()
    assert "Project instructions" not in model.turns[-1][0]["content"]
