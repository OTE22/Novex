"""Browser and coding evaluation cases: served fixtures, workspace copies, standing modes and project checks."""
import base64
import json
from pathlib import Path
import re
from urllib.request import urlopen

import pytest

from voice_agent.application.ports import Tool
from voice_agent.bootstrap import build_harness
from voice_agent.evaluation import run_cases, validate_cases, validate_grants
from voice_agent.config import AgentConfig

AGENT = Path(__file__).resolve().parents[2] / "evals" / "agent"
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode()


def call(name, arguments, key="c"):
    return {"tool_calls": [{"id": key, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}


class Browser:
    """Stands in for the Playwright server: navigation is a confirm tool that auto mode may run."""

    tools = {"browser__browser_navigate": Tool("browser__browser_navigate", "Open a URL",
                                               {"type": "object", "properties": {"url": {"type": "string"}}},
                                               "confirm", "b-nav"),
             "browser__browser_take_screenshot": Tool("browser__browser_take_screenshot", "Screenshot",
                                                      {"type": "object", "properties": {}}, "read", "b-shot")}

    def __init__(self):
        self.page = ""

    def discover(self):
        return dict(self.tools)

    def invoke(self, tool, arguments):
        if tool.name == "browser__browser_navigate":
            with urlopen(arguments["url"], timeout=5) as response:
                self.page = response.read().decode()
            return {"content": [self.page]}
        return {"content": ["Took a screenshot"], "artifacts": [{"name": "page.png", "base64": PNG}]}


class PageJudge:
    """Navigates to the prompt's URL, takes a screenshot and judges the served page."""

    def __init__(self, browser):
        self.browser, self.step = browser, 0

    def respond(self, messages, tools, emit=None):
        self.step += 1
        if self.step == 1:
            url = re.search(r"http://127\.0\.0\.1:\d+/", messages[-1]["content"]).group()
            return call("browser__browser_navigate", {"url": url}, "n")
        if self.step == 2:
            return call("browser__browser_take_screenshot", {}, "s")
        self.step = 0
        broken = "selectedOptions" not in self.browser.page
        return {"content": "Plan shown: " + ("Free" if broken else "Pro") + "\nOVERALL: " + ("FAIL" if broken else "PASS")}


def browser_harness(tmp_path):
    harness = build_harness(tmp_path)
    browser = Browser()
    harness.registry, harness.model, harness.auto_tools = browser, PageJudge(browser), {"browser__browser_navigate"}
    return harness


def test_browser_cases_serve_their_fixture_and_grade_report_and_screenshot(tmp_path):
    cases = json.loads((AGENT / "browser.json").read_text())[:2]
    harness = browser_harness(tmp_path)
    scores = run_cases(cases, harness, live=True, base=AGENT)
    harness.store.close()
    assert [s["passed"] for s in scores] == [True, True], scores
    assert scores[0]["tool_calls"] == ["browser__browser_navigate", "browser__browser_take_screenshot"]
    assert scores[1]["checks"] == {"status": True, "tools_include": True, "contains": True, "excludes": True,
                                   "screenshot": True}
    assert "models" in scores[0]


def test_a_confirm_tool_the_mode_does_not_grant_stops_the_case_at_its_approval(tmp_path):
    case = {**json.loads((AGENT / "browser.json").read_text())[0], "mode": "manual"}
    harness = browser_harness(tmp_path)
    [score] = run_cases([case], harness, live=True, base=AGENT)
    harness.store.close()
    # The runner never approves anything itself: nothing ran and the report names the waiting tool.
    assert not score["passed"] and score["status"] == "awaiting_approval"
    assert score["tool_calls"] == [] and score["awaiting"] == "browser__browser_navigate"


class Coder:
    """Reads the module, then writes the given text over it, as a coding model would."""

    def __init__(self, path, text):
        self.path, self.text, self.step = path, text, 0

    def respond(self, messages, tools, emit=None):
        self.step += 1
        if self.step == 1:
            return call("repo__read", {"path": self.path}, "r")
        if self.step == 2:
            return call("repo__write", {"path": self.path, "text": self.text, "overwrite": True}, "w")
        self.step = 0
        return {"content": "Fixed."}


SLUG = '''import re


def slugify(title):
    return "-".join(re.findall(r"[a-z0-9]+", title.lower()))
'''


def coding_harness(tmp_path, path, text):
    config = tmp_path / "profile.json"
    config.write_text(json.dumps({"chat_file_browsing": True, "chat_file_editing": True}))
    harness = build_harness(tmp_path / "data", config)
    harness.model = Coder(path, text)
    return harness


def test_coding_cases_edit_a_copy_and_pass_only_when_the_project_check_passes(tmp_path):
    case = json.loads((AGENT / "coding.json").read_text())[0]
    original = (AGENT / "fixtures/coding/slugify/text.py").read_text()
    harness = coding_harness(tmp_path, "text.py", SLUG)
    [fixed] = run_cases([case], harness, live=True, base=AGENT)
    harness.model = Coder("text.py", original)
    [unchanged] = run_cases([case], harness, live=True, base=AGENT)
    harness.store.close()
    assert fixed["passed"] and fixed["tool_calls"] == ["repo__read", "repo__write"], fixed
    assert fixed["check"]["exit_code"] == 0 and "ok" in fixed["check"]["output"]
    assert not unchanged["passed"] and unchanged["checks"]["check"] is False
    assert "AssertionError" in unchanged["check"]["output"]
    # The fixture itself is never touched; each case works on its own temporary copy.
    assert (AGENT / "fixtures/coding/slugify/text.py").read_text() == original


def test_restored_check_files_stop_a_model_from_passing_by_rewriting_the_test(tmp_path):
    case = json.loads((AGENT / "coding.json").read_text())[0]
    harness = coding_harness(tmp_path, "check_text.py", "print('ok')\n")
    [score] = run_cases([case], harness, live=True, base=AGENT)
    harness.store.close()
    assert score["tool_calls"] == ["repo__read", "repo__write"] and not score["passed"]


def test_cases_that_act_need_live_and_fixtures_stay_inside_the_dataset_folder():
    browser = json.loads((AGENT / "browser.json").read_text())
    coding = json.loads((AGENT / "coding.json").read_text())
    validate_cases(browser + coding, False, True, AGENT)
    with pytest.raises(ValueError, match="--live"):
        validate_cases(browser, False, False, AGENT)
    with pytest.raises(ValueError, match="inside"):
        validate_cases([{**coding[0], "workspace": "../regression"}], False, True, AGENT)
    with pytest.raises(ValueError, match="tools_include"):
        validate_cases([{"id": "x", "prompt": "hi"}], False)
    with pytest.raises(ValueError, match="check"):
        validate_cases([{"id": "x", "prompt": "hi", "tools": [], "check": ["{python}"]}], False, True, AGENT)
    with pytest.raises(ValueError, match="not both"):
        validate_grants(AgentConfig(), True, True)


class TeamLead:
    """Delegates the team fixture's two bugs to two helpers, each proposing the fix inside its own folder."""

    FIXES = {"backend": ("backend/prices.py", 'item["price"] for item', 'item["price"] * item["quantity"] for item'),
             "frontend": ("frontend/format.py", "cents / 10:", "cents / 100:")}

    def __init__(self, delegate=True, share=False):
        self.delegate, self.share = delegate, share

    def respond(self, messages, tools, on_text=None):
        if messages[0]["content"].startswith("Research this objective"):
            return {**self.helper(messages), "usage": {"prompt_tokens": 100, "completion_tokens": 20}}
        return self.lead(messages)

    def helper(self, messages):
        area = messages[1]["content"]
        steps = sum(m["role"] == "tool" for m in messages)
        if self.share:
            if steps == 0:
                return call("share_finding", {"text": f"{area} keeps money in cents."})
            return {"content": f"{area} uses cents."}
        path, old, new = self.FIXES[area]
        if steps == 0:
            return call("propose_edit", {"path": path, "old_text": old, "new_text": new})
        return {"content": f"Proposed the {area} fix."}

    def lead(self, messages):
        if not any(m["role"] == "tool" for m in messages):
            if not self.delegate:
                return {"content": "I looked and both files are fine, in cents."}
            objectives = (["backend", "frontend"] if self.share else
                          [{"objective": area, "paths": [area]} for area in ("backend", "frontend")])
            return call("delegate_research", {"objectives": objectives}, "d")
        return {"content": "Both files keep money in cents; fixed and checked."}


class TeamVerifier:
    """Stands in for the Docker verifier: runs the fixture's own check on the combined result."""

    @property
    def config(self):
        from voice_agent.config import VerifyConfig
        return VerifyConfig(image="python:3.12-slim", commands={"test": "python check_team.py"})

    def schema(self):
        return {"type": "object", "additionalProperties": False,
                "properties": {"check": {"type": "string", "enum": ["test"]}}}

    def run(self, root, arguments):
        import subprocess
        import sys
        done = subprocess.run([sys.executable, "check_team.py"], cwd=root, capture_output=True, text=True)
        return {"check": "test", "passed": done.returncode == 0, "exit_code": done.returncode, "output": done.stdout}


def team_harness(tmp_path, model):
    from voice_agent.application.harness.subagent_manager import DelegatingRegistry
    harness = coding_harness(tmp_path, "unused", "")
    harness.model = model
    harness.registry = DelegatingRegistry(harness.registry, model, reads=3)
    harness.chat_files = type("Verified", (harness.chat_files,), {"verifier": TeamVerifier()})
    return harness


def test_a_team_case_passes_when_two_helpers_fix_their_areas_and_the_final_check_runs(tmp_path):
    case = json.loads((AGENT / "team.json").read_text())[0]
    harness = team_harness(tmp_path, TeamLead())
    [score] = run_cases([case], harness, live=True, base=AGENT)
    harness.store.close()
    assert score["passed"], score
    assert score["checks"]["helpers"] and score["check"]["exit_code"] == 0
    assert score["helpers"]["answered"] == 2 and score["helpers"]["changes_queued"] == 2 == score["helpers"]["proposals"]
    assert score["helpers"]["assigned_helpers"] == score["helpers"]["proposing_helpers"] == 2
    assert score["helpers"]["queued_helpers"] == 2
    assert score["helpers"]["final_check"] == "test" and score["helpers"]["checks"] == {
        "min": True, "proposed": True, "final_check": True}
    assert score["tool_calls"] == ["delegate_research", "repo__edit", "repo__edit", "repo__verify"]
    # Helpers' model calls count in the reported usage.
    assert score["usage"]["helper_calls"] == 4 and score["usage"]["calls"] >= 6
    assert score["usage"]["input"] >= 400 and score["usage"]["output"] >= 80


def test_a_team_case_fails_when_the_lead_answers_alone(tmp_path):
    case = json.loads((AGENT / "team.json").read_text())[0]
    harness = team_harness(tmp_path, TeamLead(delegate=False))
    [score] = run_cases([case], harness, live=True, base=AGENT)
    harness.store.close()
    assert not score["passed"]
    assert score["helpers"]["checks"] == {"min": False, "proposed": False, "final_check": False}
    assert score["checks"]["check"] is False


def test_helpers_that_share_findings_pass_the_research_team_case(tmp_path):
    case = json.loads((AGENT / "team.json").read_text())[1]
    harness = team_harness(tmp_path, TeamLead(share=True))
    [score] = run_cases([case], harness, live=True, base=AGENT)
    harness.store.close()
    assert score["passed"], score
    assert score["helpers"]["sharing_helpers"] == 2
    assert score["helpers"]["findings"] == 2 and score["helpers"]["checks"] == {"min": True, "shared": True}


def test_one_failing_case_is_reported_and_the_others_still_run(tmp_path):
    # The harness turns a model error into a failed session itself; this one escapes it, as a broken
    # store or workspace would, and must still not lose the other case.
    cases = json.loads((AGENT / "coding.json").read_text())
    harness = coding_harness(tmp_path, "text.py", SLUG)
    share, calls = harness.share_repository, []

    def flaky(*args):
        calls.append(args)
        if len(calls) == 1:
            raise OSError("disk went away\nwith detail")
        return share(*args)
    harness.share_repository = flaky
    scores = run_cases([cases[0], {**cases[0], "id": "again"}], harness, live=True, base=AGENT)
    harness.store.close()
    assert [s["case"] for s in scores] == ["coding-fix-slugify", "again"]
    assert scores[0] | {"seconds": 0} == {"case": "coding-fix-slugify", "cohort": "coding", "passed": False,
                                          "checks": {"ran": False}, "seconds": 0, "status": "error",
                                          "error": "OSError: disk went away with detail"}
    assert scores[1]["passed"], scores[1]


def test_a_case_past_its_time_limit_stops_and_fails(tmp_path, monkeypatch):
    import voice_agent.evaluation as evaluation
    monkeypatch.setattr(evaluation, "CASE_SECONDS", 0)
    case = json.loads((AGENT / "coding.json").read_text())[0]
    harness = coding_harness(tmp_path, "text.py", SLUG)
    [score] = run_cases([case], harness, live=True, base=AGENT)
    harness.store.close()
    assert not score["passed"] and score["checks"]["time"] is False and score["timed_out_after"] == 0
    assert score["tool_calls"] == []


def test_team_fields_are_validated_and_need_a_delegating_profile(monkeypatch):
    team = json.loads((AGENT / "team.json").read_text())
    validate_cases(team, False, True, AGENT)
    for bad in ({"min": 0}, {"min": True}, {"proposed": "yes"}, {"helpers": 2}, {}):
        with pytest.raises(ValueError, match="helpers"):
            validate_cases([{**team[0], "helpers": bad}], False, True, AGENT)
    with pytest.raises(ValueError, match="workspace"):
        validate_cases([{"id": "x", "prompt": "hi", "tools": [], "helpers": {"final_check": True}}], False)
    with pytest.raises(ValueError, match="seconds"):
        validate_cases([{"id": "x", "prompt": "hi", "tools": [], "seconds": 0}], False)
    import sys
    from voice_agent.evaluation import main
    monkeypatch.setattr(sys, "argv", ["evaluation", str(AGENT / "team.json"), "--live"])
    with pytest.raises(SystemExit):
        main()

@pytest.mark.parametrize("outcome", ["pending", "failed", "skipped", "different_call"])
def test_helper_check_requires_success_from_the_matching_execution(outcome):
    from voice_agent.evaluation import FINAL_CHECK, grade_helpers
    state = {"helpers": {"one": {"status": "done"}}}
    pending = {"id": "expected", "tool": "repo__verify", "proposed_by": FINAL_CHECK, "arguments": {"check": "test"}}
    events = [{"kind": "tool_requested", "state": {"pending": pending}}]
    if outcome == "skipped":
        events.append({"kind": "action_declined", "state": {}})
    if outcome in {"failed", "different_call"}:
        events.append({"kind": "tool_completed", "state": {"last_verification": {
            "id": "expected" if outcome == "failed" else "other", "passed": outcome != "failed"}}})
    passed, evidence = grade_helpers(state, events, {"final_check": True})
    assert not passed and evidence["final_check"] == "test" and not evidence["final_check_passed"]


def test_docker_grader_quotes_arguments_and_keeps_profile_setup_out(tmp_path, monkeypatch):
    from voice_agent.evaluation import run_check
    from voice_agent.infrastructure.verification import DockerVerifier
    import shlex

    case = {"check": ["{python}", "my tests.py", "literal $arg; words"], "restore": ["my tests.py"]}
    source, changed = tmp_path / "original", tmp_path / "copy"
    source.mkdir()
    changed.mkdir()
    (source / "my tests.py").write_text("assert True")
    (changed / "my tests.py").write_text("changed by model")

    def verify(self, folder, args):
        assert folder == changed and (folder / "my tests.py").read_text() == "assert True"
        assert args == {"check": "grade"} and self.config.image == "python:3.12-slim"
        assert not self.config.network and not self.config.setup
        assert shlex.split(self.config.commands["grade"]) == ["python", "my tests.py", "literal $arg; words"]
        return {"passed": False, "exit_code": 1, "output": "assertion failed", "sandbox": {"network": "off"}}

    monkeypatch.setattr(DockerVerifier, "run", verify)
    passed, result = run_check(case, source, changed, "python:3.12-slim")
    assert not passed and result["environment"] == "docker" and result["sandbox"]["network"] == "off"
    assert result["exit_code"] == 1


def test_docker_grader_unavailable_never_runs_the_model_output_on_the_host(tmp_path, monkeypatch):
    import voice_agent.evaluation as evaluation
    from voice_agent.infrastructure.verification import DockerVerifier, VerifyRefused
    from unittest.mock import Mock
    case = json.loads((AGENT / "coding.json").read_text())[0]
    harness = coding_harness(tmp_path, "text.py", SLUG)
    try:
        with pytest.raises(ValueError):
            run_cases([case], harness, live=True, base=AGENT, check_image="invalid image")
        assert harness.model.step == 0
        with pytest.raises(ValueError, match="workspace checks"):
            run_cases([{"id": "x", "prompt": "x", "tools": []}], harness, live=True, base=AGENT,
                      check_image="python:3.12-slim")
        host = Mock(side_effect=AssertionError("no host execution"))
        monkeypatch.setattr(evaluation.subprocess, "run", host)
        monkeypatch.setattr(DockerVerifier, "run", Mock(side_effect=VerifyRefused("engine offline")))
        score, = run_cases([case], harness, live=True, base=AGENT, check_image="python:3.12-slim")
        assert not score["passed"] and "engine offline" in score["error"]
        host.assert_not_called()
    finally:
        harness.store.close()


def test_repeat_contributions_cannot_replace_a_second_helper_or_another_team():
    from voice_agent.evaluation import grade_helpers

    state = {"helpers": {str(i): {"call": "team", "index": i, "status": "done"} for i in (1, 2)},
             "findings": [{"call": "team", "helper": 1}] * 2}
    events = [{"kind": "tool_requested", "state": {"pending": {
        "tool": "repo__edit", "id": str(i), "proposed_by": "helper 1", "delegation_id": "team", "helper_index": 1,
    }}} for i in (1, 2)]
    for required in ("proposed", "shared"):
        passed, evidence = grade_helpers(state, events, {"min": 2, required: True})
        assert not passed and evidence["checks"] == {"min": True, required: False}
        assert evidence["queued_helpers"] == evidence["sharing_helpers"] == 1
    state["helpers"]["2"]["call"] = "different"
    assert not grade_helpers(state, events, {"min": 2})[0]


def test_a_passing_check_for_another_delegation_never_counts():
    from voice_agent.evaluation import FINAL_CHECK, grade_helpers

    state = {"helpers": {"one": {"call": "first", "index": 1, "status": "done"}}}
    pending = {"id": "run", "tool": "repo__verify", "proposed_by": FINAL_CHECK,
               "arguments": {"check": "test"}, "delegation_id": "second"}
    events = [{"kind": "tool_requested", "state": {"pending": pending}},
              {"kind": "tool_completed", "state": {"last_verification": {"id": "run", "passed": True}}}]
    assert not grade_helpers(state, events, {"final_check": True})[0]
    pending["delegation_id"] = "first"
    assert grade_helpers(state, events, {"final_check": True})[0]
