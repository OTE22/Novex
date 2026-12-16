"""Long tasks: /reset continues from a written handoff note, and an optional reviewer checks final answers."""
import json
from uuid import uuid4

from voice_agent.application.harness import answer_review
from voice_agent.application.harness.compaction import context_messages
from tests.integration.test_permission_modes import Scripted, editing_harness, set_mode

EDIT = ("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"})


def finish(h, sid, text):
    h.turn("local", sid, text, h.get("local", sid)["revision"], uuid4().hex)
    while h.dispatch_one():
        pass
    return h.get("local", sid)


def test_reset_keeps_only_a_handoff_note_in_context_and_writes_the_memory_file(tmp_path):
    model = Scripted(EDIT)
    h, sid, _ = editing_harness(tmp_path, model)
    set_mode(h, sid, "accept-edits")
    finish(h, sid, "rename the value in app.py")
    before = h.get("local", sid)
    key = uuid4().hex
    state = h.submit("local", sid, "/reset", before["revision"], key)
    assert h.submit("local", sid, "/reset", before["revision"], key)["sequence"] == state["sequence"]
    note = state["compaction"]["summary"]
    assert "Files changed in this session: app.py" in note and "Most recent request: rename the value" in note
    assert state["context_start"] == len(state["history"]) == len(before["history"])
    messages = context_messages(state)
    assert [m["role"] for m in messages] == ["system", "user"] and messages[1]["content"].endswith(note)
    assert "Handoff note" in (h.session_dir / f"{sid}.md").read_text(encoding="utf-8")
    assert [e["kind"] for e in h.events("local", sid, 0)][-1] == "context_reset"


class Reviewed(Scripted):
    """Answers, is reviewed (revise once), then answers again; records what the agent was told."""

    def __init__(self):
        super().__init__()
        self.prompts, self.replies = [], [{"content": "All tests pass."},
                                         {"content": '{"verdict": "revise", "feedback": "No test was run."}'},
                                         {"content": "I did not run tests; nothing was verified."}]

    def respond(self, messages, tools, on_text=None):
        self.prompts.append(messages)
        return self.replies.pop(0)


def test_the_reviewer_sends_an_unsupported_answer_back_once_then_the_agent_answers(tmp_path):
    model = Reviewed()
    h, sid, _ = editing_harness(tmp_path, model)
    h.review_answers = True
    state = finish(h, sid, "fix the bug and run the tests")
    assert state["status"] == "done" and state["message"] == "I did not run tests; nothing was verified."
    assert state["answer_review"] == {"verdict": "revise", "feedback": "No test was run."}
    told = model.prompts[2][-1]["content"]
    assert "No test was run." in told and "All tests pass." in told
    assert "Draft answer:\nAll tests pass." in model.prompts[1][1]["content"]
    assert [m["content"] for m in state["history"] if m["role"] == "assistant" and m.get("content")][-1] == state["message"]
    assert "All tests pass." not in json.dumps(state["history"])
    kinds = [e["kind"] for e in h.events("local", sid, 0)]
    assert kinds.count("answer_reviewed") == 1


def test_an_unreadable_review_keeps_the_answer():
    assert answer_review.verdict({"content": "looks fine"}) == ("pass", "")
    assert answer_review.verdict({"content": '{"verdict":"revise"}'}) == ("pass", "")
    assert answer_review.verdict({"content": 'x {"verdict":"revise","feedback":"run it"} y'}) == ("revise", "run it")


def test_a_step_that_keeps_crashing_is_stopped_after_three_attempts_not_retried_forever(tmp_path, monkeypatch, caplog):
    """A bug that makes a step raise before its outcome is recorded must not loop (repeating the model call):
    after three crashes at the same journal position the session is failed with a message saying so."""
    import asyncio
    from unittest.mock import Mock
    from voice_agent.application.harness.agent_loop import AgentHarness
    from voice_agent.bootstrap import build_harness
    from voice_agent.infrastructure.workers.dispatch import MAX_STEP_FAILURES, dispatch_jobs
    h = build_harness(tmp_path / "data")
    h.model = Mock()
    h.retention_days = None
    sid = h.start("local", "UTC", "crash-start")["id"]
    h.turn("local", sid, "hello", 0, "crash-turn")
    attempts = []

    def crash(self, job=None, *, lease=None, span_out=None):
        attempts.append(job[1]["sequence"] if job else None)
        raise TypeError("a bug")
    monkeypatch.setattr(AgentHarness, "_dispatch_one", crash)

    async def work():
        stop = asyncio.Event()
        task = asyncio.create_task(dispatch_jobs(h, stop, lambda: None))
        await asyncio.sleep(2.5)
        stop.set()
        await task
    asyncio.run(work())
    state = h.get("local", sid)
    assert len(attempts) == MAX_STEP_FAILURES, attempts
    assert state["status"] == "failed" and "failed 3 times in a row (TypeError)" in state["message"]
    assert [e["kind"] for e in h.events("local", sid, 0)][-1] == "failed"
    logged = [r.getMessage() for r in caplog.records if "Worker step failed" in r.getMessage()]
    assert logged and all("TypeError at test_long_tasks.py:" in line and "in crash" in line and "a bug" not in line
                          for line in logged), "where it failed, never the message"
    h.store.close()
