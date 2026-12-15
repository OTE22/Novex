"""Like Codex, Novex tests what it changed before it answers, in the Docker sandbox and under the permission mode."""
from voice_agent.config import VerifyConfig
from tests.integration.test_delegation import FakeVerifier, call, editing_session, run_until_approval

EDIT = ("repo__edit", {"path": "web/app.js", "old_text": "'Old'", "new_text": "'New'"})


class Scripted:
    """Replies in order and records the instructions and results each model call saw."""

    def __init__(self, *replies):
        self.replies, self.seen = list(replies), []

    def respond(self, messages, tools, on_text=None):
        self.seen.append(messages)
        return self.replies.pop(0)


def verified(h, after_edits=True):
    verifier = FakeVerifier()
    if not after_edits:
        verifier.__class__ = type("Off", (FakeVerifier,), {"config": property(lambda self: VerifyConfig(
            image="python:3.12-slim", commands={"lint": "ruff check .", "test": "pytest -q"}, after_edits=False))})
    h.chat_files = type("Verified", (h.chat_files,), {"verifier": verifier})
    return verifier


def run(h, sid, text):
    h.turn("local", sid, text, h.get("local", sid)["revision"], text)
    while h.dispatch_one():
        pass
    return h.get("local", sid)


def test_edits_are_tested_before_the_answer_and_the_model_is_told_to(tmp_path):
    model = Scripted(call(*EDIT), {"content": "Renamed the title."}, {"content": "Renamed the title; tests pass."})
    h, sid, project = editing_session(tmp_path, model, mode="accept-edits")
    verifier = verified(h)
    try:
        state = run(h, sid, "rename the title")
        assert "Test what you change" in model.seen[0][0]["content"]
        assert verifier.runs == [("test", "const title = 'New';\n")], "the full check ran once, on the edited copy"
        started = [e["state"]["pending"] for e in h.events("local", sid, 0) if e["kind"] == "tool_started"]
        assert [c["tool"] for c in started] == ["repo__edit", "repo__verify"]
        assert started[-1]["proposed_by"] == "final check of this turn's changes"
        assert any('"passed": true' in m["content"] for m in model.seen[-1] if m["role"] == "tool")
        assert state["status"] == "done" and state["message"] == "Renamed the title; tests pass."
    finally:
        h.store.close()


def test_the_check_asks_in_manual_mode_and_skipping_it_is_not_asked_again(tmp_path):
    model = Scripted(call(*EDIT), {"content": "Done."}, {"content": "Done, untested."})
    h, sid, project = editing_session(tmp_path, model)
    verifier = verified(h)
    try:
        h.turn("local", sid, "rename", h.get("local", sid)["revision"], "rename")
        edit = run_until_approval(h, sid)
        h.decide("local", sid, "approve", edit["revision"], "edit")
        check = run_until_approval(h, sid)
        assert check["pending"]["tool"] == "repo__verify" and check["status"] == "awaiting_approval"
        h.decide("local", sid, "skip", check["revision"], "check")
        while h.dispatch_one():
            pass
        state = h.get("local", sid)
        assert state["status"] == "done" and state["message"] == "Done, untested." and verifier.runs == []
    finally:
        h.store.close()


def test_no_check_without_a_successful_edit_after_the_last_one_or_when_switched_off(tmp_path):
    # Already tested by the model itself: no second run.
    model = Scripted(call(*EDIT), call("repo__verify", {"check": "lint"}), {"content": "Done."})
    h, sid, project = editing_session(tmp_path, model, mode="accept-edits")
    verifier = verified(h)
    try:
        run(h, sid, "rename")
        assert [r[0] for r in verifier.runs] == ["lint"]
    finally:
        h.store.close()
    # A failed edit changed nothing.
    model = Scripted(call("repo__edit", {"path": "web/app.js", "old_text": "missing", "new_text": "x"}),
                     {"content": "Could not edit."})
    (tmp_path / "failed").mkdir()
    h, sid, project = editing_session(tmp_path / "failed", model, mode="accept-edits")
    verifier = verified(h)
    try:
        assert run(h, sid, "rename")["message"] == "Could not edit." and verifier.runs == []
    finally:
        h.store.close()
    # verify.after_edits false: neither the instruction nor the check.
    model = Scripted(call(*EDIT), {"content": "Done."})
    (tmp_path / "off").mkdir()
    h, sid, project = editing_session(tmp_path / "off", model, mode="accept-edits")
    verifier = verified(h, after_edits=False)
    try:
        assert run(h, sid, "rename")["message"] == "Done." and verifier.runs == []
        assert "Test what you change" not in model.seen[0][0]["content"]
    finally:
        h.store.close()
