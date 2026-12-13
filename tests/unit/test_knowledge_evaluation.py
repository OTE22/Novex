"""Exercise synthetic grading without sending prompts or using the operator's model."""
import json
from pathlib import Path
import runpy
from types import SimpleNamespace

import httpx
import pytest

from voice_agent.infrastructure.llm.chat import ChatModel


grade = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/evaluate-knowledge-operations.py"))["live_grade"]


@pytest.mark.parametrize("answer, line, exact, cited", [
    ("5 seconds", 4, True, True),
    ("5", 4, False, True),
    ("5 seconds", 1, True, False),
])
def test_positive_model_verdict_cannot_override_exact_checks(monkeypatch, answer, line, exact, cited):
    calls = []

    def respond(self, messages, tools):
        assert not tools
        calls.append(self.config.model)
        if len(calls) == 1:
            assert "L4 · Timeout = 5 seconds" in messages[1]["content"]
            return {"content": json.dumps(dict(answer=answer, line=line))}
        return {"content": '{"correct":true}'}

    monkeypatch.setattr(ChatModel, "respond", respond)
    checks, details = grade(SimpleNamespace(model="reader", judge="judge"), "Timeout?",
                            "Test.md @f00 L4 · Timeout = 5 seconds", "5 seconds", 4)
    assert calls == ["reader", "judge"]
    assert checks == {"judge": True, "model_line": cited, "exact_answer": exact}
    assert details == dict(expected="5 seconds", expected_line=4, answer=answer, line=line)


@pytest.mark.parametrize("stage", ["answer", "judge"])
def test_failed_grade_retains_independent_checks_without_transport_text(monkeypatch, stage):
    def respond(self, messages, tools):
        if self.config.model == stage:
            raise httpx.ReadTimeout("sensitive provider text")
        return {"content": '{"answer":"east","line":6}'}

    monkeypatch.setattr(ChatModel, "respond", respond)
    checks, details = grade(SimpleNamespace(model="answer", judge="judge"), "Region?",
                            "Test.md @f00 L6 · Region = east", "east", 6)
    assert checks == dict(exact_answer=stage == "judge", model_line=stage == "judge", judge=False)
    assert details["error_stage"] == stage and details["error_type"] == "ReadTimeout"
    assert "sensitive" not in json.dumps(details)
