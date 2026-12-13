"""The release checks run synthetic profiles only and compare independently recorded Opik evidence."""
from pathlib import Path
import runpy

import pytest

from voice_agent.config import AgentConfig

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
profile_for = runpy.run_path(str(SCRIPTS / "verify-live.py"))["profile_for"]
matches = runpy.run_path(str(SCRIPTS / "check-opik.py"))["matches"]


@pytest.mark.parametrize("name", ["offline", "sandbox", "model-worker", "coding", "team", "browser"])
def test_live_profiles_are_independent_of_the_operators_checkout_and_connectors(name):
    original = AgentConfig(name="Novex", model="host/main", fallbacks=["host/paid"], chat_file_browsing=True,
                           workspace_folder="private", everyday_tools=True, user_skills=True,
                           servers={"personal": {"url": "https://example.org/mcp", "tools": {"list": "read"}}},
                           opik_content=True)
    config, flags = profile_for(name, original)
    assert not config.get("fallbacks") and not config.get("workspace_folder")
    assert not config["user_skills"] and not config["everyday_tools"] and not config["opik_content"]
    assert "personal" not in config.get("servers", {})
    if name in {"coding", "team"}:
        assert "--check-image" in flags and "--allow-host-check" not in flags
    if name in {"sandbox", "model-worker"}:
        assert config["servers"]["worker"]["tools"] == {"run_python": "confirm"}
        assert flags == ["--sandbox-check"]
    if name == "browser":
        server = config["servers"]["browser"]
        assert "--offline" in server["command"] and server["command"][-1] == "127.0.0.1"
        assert "browser_run_code" not in server["tools"]
    if name in {"offline", "sandbox"}:
        assert "model" not in config


def test_opik_readback_rejects_disconnected_helpers_incomplete_spans_and_missing_approvals():
    case = {"case": "fixture", "turn_trace_id": "r", "status": "done", "passed": True,
            "tool_calls": ["delegate_research"], "usage": {"calls": 1, "helper_calls": 1}}
    evaluation = {"project_id": "p", "name": "evaluation/fixture", "metadata": {"turn_trace_id": "r"},
                  "output": {"passed": True}}
    root = {"project_id": "p", "id": "r", "output": {"status": "done"}, "end_time": 1}
    tool = {"trace_id": "r", "id": "tool", "name": "delegate_research", "type": "tool", "end_time": 1}
    llm = {"trace_id": "r", "id": "llm", "name": "delegate", "type": "llm", "end_time": 1,
           "parent_span_id": "tool"}
    assert matches(case, evaluation, root, [tool, llm], "p")
    for bad in [{"parent_span_id": "different"}, {"trace_id": "other"}, {"end_time": None}]:
        assert not matches(case, evaluation, root, [tool, {**llm, **bad}], "p")
    assert not matches(case, evaluation, root, [tool], "p")
    case["sandbox"] = {"approvals": 1, "call_id": "expected"}
    assert not matches(case, evaluation, root, [tool, llm], "p")
