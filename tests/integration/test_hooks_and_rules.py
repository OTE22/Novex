"""Hooks, permission rules and layered settings decide tool calls in one fixed order around the mode."""
import json
import sys
from uuid import uuid4

import pytest

from voice_agent.application.harness.hooks import HookBus
from voice_agent.application.harness.permission_rules import PermissionRules, parse_rule, subject
from voice_agent.bootstrap import build_harness
from voice_agent.config_layers import ProjectTrust, explain, load
from tests.integration.test_permission_modes import Scripted, set_mode

EDIT = ("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"})


def harness(tmp_path, model, **profile):
    config = tmp_path / "profile.json"
    config.write_text(json.dumps({"chat_file_browsing": True, "chat_file_editing": True, **profile}))
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    (project / "app.py").write_text("value = 'old'\n")
    h = build_harness(tmp_path / "data", config)
    h.model = model
    sid = h.start("local", "UTC", uuid4().hex)["id"]
    h.share_repository("local", sid, str(project), 0, uuid4().hex)
    return h, sid, project


def ask(h, sid, text="change it", remote=False):
    h.turn("local", sid, text, h.get("local", sid)["revision"], uuid4().hex, remote=remote)
    assert h.dispatch_one()
    return h.get("local", sid)


def test_rules_parse_and_match_the_call_subject():
    assert parse_rule("repo__shell(git push*)") == ("repo__shell", "git push*")
    assert parse_rule("browser__*") == ("browser__*", None)
    with pytest.raises(ValueError):
        parse_rule("repo__shell(")
    assert subject({"path": "src\\a.py"}) == "src/a.py"
    rules = PermissionRules.from_layers([("profile", {"deny": ["repo__shell(git push*)"]})])
    call = {"tool": "repo__shell", "arguments": {"command": "git push origin main"}}
    assert rules.first("deny", call) == "repo__shell(git push*)"
    assert rules.first("deny", {**call, "arguments": {"command": "git status"}}) is None


def test_a_deny_rule_refuses_the_call_even_in_accept_edits_and_tells_the_model(tmp_path):
    model = Scripted(EDIT)
    h, sid, project = harness(tmp_path, model, permissions={"deny": ["repo__edit(app.py)"]})
    set_mode(h, sid, "accept-edits")
    state = ask(h, sid)
    assert state["status"] == "queued" and state["pending"] is None
    result = json.loads(state["history"][-1]["content"])
    assert result["blocked_by"] == "repo__edit(app.py)" and "deny" in result["error"]
    assert h.dispatch_one()
    assert h.get("local", sid)["status"] == "done"
    assert (project / "app.py").read_text() == "value = 'old'\n"
    assert [e["kind"] for e in h.events("local", sid, 0)].count("tool_denied") == 1


def test_a_denied_call_from_a_reasoning_model_keeps_its_continuation_and_the_turn_goes_on(tmp_path):
    """A reasoning model returns a continuation with its tool call. Refusing the call leaves nothing pending;
    the step must still commit, with the continuation kept under the refused call's id."""
    class Reasoning(Scripted):
        def respond(self, messages, tools, on_text=None):
            reply = super().respond(messages, tools, on_text)
            if reply.get("tool_calls"):
                reply["_novex_continuation"] = {"reasoning": "read it to answer"}
            return reply

    h, sid, _project = harness(tmp_path, Reasoning(("repo__read", {"path": ".env"})),
                               permissions={"deny": ["repo__read(*.env)"]})
    state = ask(h, sid)
    assert state["status"] == "queued" and state["pending"] is None, "the refusal committed"
    call = state["history"][-2]["tool_calls"][0]["id"]
    assert h.store.model_continuations("local", sid, [call]) == {call: {"reasoning": "read it to answer"}}
    assert h.dispatch_one() and h.get("local", sid)["status"] == "done"


def test_an_ask_rule_asks_even_in_accept_edits_and_offers_no_mode_upgrade(tmp_path):
    h, sid, _ = harness(tmp_path, Scripted(EDIT), permissions={"ask": ["repo__edit"]})
    set_mode(h, sid, "accept-edits")
    state = ask(h, sid)
    assert state["status"] == "awaiting_approval"
    assert "ask repo__edit" in state["pending"]["review_reason"] and "upgrade" not in state["pending"]


def test_an_allow_rule_approves_in_manual_mode_but_never_a_remote_turn(tmp_path):
    model = Scripted(EDIT)
    h, sid, project = harness(tmp_path, model, permissions={"allow": ["repo__edit(app.py)"]})
    state = ask(h, sid)
    assert state["status"] == "approved" and state["pending"]["approval"] == "rule"
    assert h.dispatch_one()
    assert (project / "app.py").read_text() == "value = 'new'\n"
    assert h.dispatch_one()  # the model's answer
    (project / "app.py").write_text("value = 'old'\n")
    model.calls.append(EDIT)
    state = ask(h, sid, remote=True)
    assert state["status"] == "awaiting_approval"


def test_a_grant_whose_rule_is_removed_before_dispatch_asks_again(tmp_path):
    h, sid, project = harness(tmp_path, Scripted(EDIT), permissions={"allow": ["repo__edit"]})
    assert ask(h, sid)["status"] == "approved"
    h.permissions = PermissionRules()
    assert h.dispatch_one()
    assert h.get("local", sid)["status"] == "awaiting_approval"
    assert (project / "app.py").read_text() == "value = 'old'\n"


def test_hooks_run_in_order_deny_wins_and_a_failing_hook_denies(tmp_path):
    h, sid, _ = harness(tmp_path, Scripted(EDIT, EDIT, EDIT))
    seen = []
    h.hooks = HookBus()
    h.hooks.on("tool.before", lambda p: seen.append(("first", p["tool"], p["arguments"]["path"])) or {"decision": "allow"})
    h.hooks.on("tool.before", lambda p: {"decision": "deny", "reason": "not today"}, matcher="repo__*")
    state = ask(h, sid)
    assert json.loads(state["history"][-1]["content"])["error"] == "not today"
    assert seen == [("first", "repo__edit", "app.py")]

    h.hooks = HookBus()
    h.hooks.on("tool.before", lambda p: 1 / 0, name="broken")
    assert h.dispatch_one()
    state = h.get("local", sid)
    assert "The broken hook failed: ZeroDivisionError" in json.loads(state["history"][-1]["content"])["error"]

    h.hooks = HookBus()
    h.hooks.on("tool.before", lambda p: {"decision": "allow", "reason": "reviewed by CI"})
    assert h.dispatch_one()
    state = h.get("local", sid)
    assert state["status"] == "approved" and state["pending"]["approval"] == "hook"


def test_a_command_hook_receives_json_and_exit_code_two_denies(tmp_path):
    script = tmp_path / "guard.py"
    script.write_text("import json,sys\nevent=json.load(sys.stdin)\n"
                      "sys.stderr.write('no edits to '+event['arguments']['path'])\nsys.exit(2)\n")
    h, sid, _ = harness(tmp_path, Scripted(EDIT),
                        hooks=[{"event": "tool.before", "matcher": "repo__edit", "command": [sys.executable, str(script)]}])
    state = ask(h, sid)
    assert json.loads(state["history"][-1]["content"])["error"] == "no edits to app.py"


def test_observing_hooks_see_the_lifecycle_without_results(tmp_path):
    h, _, project = harness(tmp_path, Scripted(EDIT))
    events = []
    h.hooks = HookBus()
    for event in ("session.start", "turn.start", "tool.after", "turn.end", "approval.requested", "session.end"):
        h.hooks.on(event, events.append)
    sid = h.start("local", "UTC", key := uuid4().hex)["id"]
    h.start("local", "UTC", key)  # a retried command does not fire again
    h.share_repository("local", sid, str(project), 0, uuid4().hex)
    h.submit("local", sid, "change it", h.get("local", sid)["revision"], uuid4().hex)
    assert h.dispatch_one()
    h.decide("local", sid, "approve", h.get("local", sid)["revision"], uuid4().hex)
    assert h.dispatch_one() and h.dispatch_one()
    h.end("local", sid, h.get("local", sid)["revision"], uuid4().hex)
    assert [e["event"] for e in events] == ["session.start", "turn.start", "approval.requested", "tool.after",
                                            "turn.end", "session.end"]
    after = events[3]
    assert after["tool"] == "repo__edit" and after["ok"] is True and "result" not in after


def test_a_disabled_mode_cannot_be_chosen_and_an_old_session_in_it_asks(tmp_path):
    h, sid, _ = harness(tmp_path, Scripted(EDIT))
    set_mode(h, sid, "accept-edits")
    h.disabled_modes = frozenset({"accept-edits"})
    with pytest.raises(ValueError, match="turned off"):
        set_mode(h, sid, "accept-edits")
    assert ask(h, sid)["status"] == "awaiting_approval"


def test_project_rules_deny_always_but_allow_only_when_trusted(tmp_path, monkeypatch):
    monkeypatch.setenv("NOVEX_HOME", str(tmp_path / "home"))
    model = Scripted(EDIT)
    h, sid, project = harness(tmp_path, model)
    (project / ".novex").mkdir()
    settings = project / ".novex" / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": ["repo__edit"]}}))
    assert ask(h, sid)["status"] == "awaiting_approval"
    h.decide("local", sid, "skip", h.get("local", sid)["revision"], uuid4().hex)
    assert h.dispatch_one()  # the model answers after the skip
    model.calls.append(EDIT)
    ProjectTrust().set(project)
    assert ask(h, sid)["status"] == "approved"
    settings.write_text(json.dumps({"permissions": {"deny": ["repo__*"]}}))
    rules = h.rules_for(h.get("local", sid))
    assert rules.deny == ["repo__*"] and rules.to_dict()["deny"][0]["source"] == "project"


def test_settings_layers_merge_and_managed_rules_cannot_be_removed(tmp_path, monkeypatch):
    user, managed, profile = tmp_path / "user.json", tmp_path / "managed.json", tmp_path / "profile.json"
    user.write_text(json.dumps({"max_tool_steps": 9, "permissions": {"allow": ["repo__read"]}}))
    profile.write_text(json.dumps({"max_tool_steps": 12, "permissions": {"deny": ["repo__shell(rm *)"]}}))
    managed.write_text(json.dumps({"disabled_modes": ["auto"], "permissions": {"deny": ["repo__shell(git push*)"]}}))
    monkeypatch.setenv("NOVEX_USER_SETTINGS", str(user))
    monkeypatch.setenv("NOVEX_MANAGED_SETTINGS", str(managed))
    config, origin, files = load(profile)
    assert config.max_tool_steps == 12 and origin["max_tool_steps"] == "profile"
    assert config.permissions.deny == ["repo__shell(rm *)", "repo__shell(git push*)"]
    assert config.disabled_modes == ["auto"] and origin["disabled_modes"] == "managed"
    text = "\n".join(explain(config, origin, files))
    assert "permission deny  managed  repo__shell(git push*)" in text
    assert "permission allow user     repo__read" in text
    h = build_harness(tmp_path / "data", profile)
    assert h.disabled_modes == {"auto"}
    assert h.permissions.to_dict()["deny"][1] == {"rule": "repo__shell(git push*)", "source": "managed"}
    managed.write_text("{not json")
    with pytest.raises(ValueError, match="not valid JSON"):
        load(profile)
