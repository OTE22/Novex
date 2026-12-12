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
