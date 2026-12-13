"""Consented outcomes become reviewed, reproducible guidance regressions; multilingual feedback stays classified."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from voice_agent.application.harness.learning import classify, reflect
from voice_agent.bootstrap import build_harness
from voice_agent.quality import SUITE, candidates, check_case, emit, promote

ROOT = Path(__file__).resolve().parents[2]
ZERO = dict(calls=0, failures=0, edits=0, verified=False)


def test_promoted_guidance_regressions_still_hold():
    for case in json.loads(SUITE.read_text(encoding="utf-8")):
        check_case(case)


@pytest.mark.parametrize("item", json.loads((ROOT / "evals/regression/feedback-language.json").read_text("utf-8")))
def test_english_and_arabic_feedback_reasons(item):
    assert classify(item["note"], ZERO, "bad") == item["reason"]


def test_declined_action_is_not_a_failure_and_unchecked_edits_are_reported():
    def result(name, payload):
        return [{"role": "assistant", "tool_calls": [{"id": name, "function": {"name": name, "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": name, "content": json.dumps(payload)}]
    state = {"history": [{"role": "user", "content": "fix it"},
                         *result("repo__edit", {"ok": True}),
                         *result("repo__shell", {"declined": True, "error": "The user declined this action"})]}
    facts = reflect(state)
    assert facts["declined"] == 1 and facts["failures"] == 0 and not facts["failed_last"]
    assert facts["edits"] == 1 and facts["unverified_edits"] == 1


def test_objective_outcomes_alone_raise_a_reviewable_candidate(tmp_path):
    h = build_harness(tmp_path)
    h.model = SimpleNamespace(respond=lambda *_: {"content": "ok"})
    coord = h.store.coordination
    try:
        for i in range(5):
            owner = f"user{i}"
            coord.consent(owner, True, 0)
            sid = h.start(owner, "UTC", f"{i}start")["id"]
            h.submit(owner, sid, "private request", 0, f"{i}turn", remote=True)
            assert h.dispatch_one()
            revision = h.get(owner, sid)["revision"]
            # Satisfied ratings; the objective outcome below is the only evidence of a problem.
            h.submit(owner, sid, "/rate good it ignored my instructions", revision, f"{i}rate",
                     remote=True, account_rating=True)
            with h.store._connection(write=True) as db:
                db.execute("UPDATE quality_outcomes SET failed_last=1 WHERE owner=?", (owner,))
        case, = candidates(h.store.path)["candidates"]
        assert case["bad"] == 0 and case["failed_last"] == 5 and case["category"] == "instructions"
        path, = emit({"candidates": [case]}, tmp_path / "review")
        emitted = json.loads(path.read_text("utf-8"))
        assert "private" not in json.dumps(emitted) and "user" not in json.dumps(emitted["evidence"])
        suite = tmp_path / "guidance.json"
        assert promote(path, suite) and not promote(path, suite)
        check_case(json.loads(suite.read_text("utf-8"))[0])
        tampered = {**emitted, "rule_sha256": "0" * 64}
        path.write_text(json.dumps(tampered), encoding="utf-8")
        with pytest.raises(ValueError, match="rule changed"):
            promote(path, suite)
        assert coord.consent("user0", False, 1)["enabled"] is False
        assert not candidates(h.store.path)["candidates"]
    finally:
        h.store.close()
