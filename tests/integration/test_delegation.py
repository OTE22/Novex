"""Delegated research assistants: read budget, failure isolation, superseded progress and shared-folder access."""
import json
from threading import Lock
from uuid import uuid4

import pytest

from voice_agent.application.harness.subagent_manager import DelegatingRegistry
from voice_agent.application.ports import Tool
from voice_agent.bootstrap import build_harness
from voice_agent.domain import Conflict


class Registry:
    """One read tool that counts its calls and one write tool that must never run."""

    def __init__(self):
        self.calls, self.lock = [], Lock()

    def discover(self):
        return {"read": Tool("read", "read", {"type": "object", "properties": {"q": {"type": "string"}},
                                              "additionalProperties": False}, "read", "r"),
                "write": Tool("write", "write", {"type": "object"}, "confirm", "w")}

    def invoke(self, tool, arguments):
        assert tool.policy == "read"
        with self.lock:
            self.calls.append(arguments.get("q"))
        if arguments.get("q") == "boom":
            raise RuntimeError("secret connector detail")
        return {"found": arguments.get("q")}


def call(name, arguments):
    return {"tool_calls": [{"id": uuid4().hex, "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)}}]}


class Reader:
    """Keeps reading until tools are withdrawn, so the budget is what stops it."""

    def __init__(self, query=lambda objective, step: f"{objective}-{step}"):
        self.query = query

    def respond(self, messages, tools, on_text=None):
        objective = messages[1]["content"]
        step = sum(m["role"] == "tool" for m in messages)
        assert set(tools) <= {"read", "share_finding"}
        if "read" in tools:
            return call("read", {"q": self.query(objective, step)})
        return {"content": f"{objective}: {step} reads"}


def test_each_assistant_stops_at_its_read_budget():
    registry = Registry()
    delegate = DelegatingRegistry(registry, Reader(), reads=3)
    tool = delegate.discover()["delegate_research"]
    assert tool.policy == "read" and tool.identity == "bounded-read-delegation-v2:3"
    results = delegate.invoke(tool, {"objectives": ["a", "b"]})
    assert [r["answer"] for r in results] == ["a: 3 reads", "b: 3 reads"]
    assert sorted(registry.calls) == ["a-0", "a-1", "a-2", "b-0", "b-1", "b-2"]
    assert DelegatingRegistry(registry, Reader()).discover()["delegate_research"].identity == "bounded-read-delegation-v1"
    with pytest.raises(ValueError):
        DelegatingRegistry(registry, Reader(), reads=21)


def test_one_failed_assistant_does_not_lose_the_others():
    registry = Registry()
    delegate = DelegatingRegistry(registry, Reader(lambda objective, step: objective), reads=2)
    results = delegate.invoke(delegate.discover()["delegate_research"], {"objectives": ["ok", "boom", "fine"]})
    assert results[0]["answer"] == "ok: 2 reads" and results[2]["answer"] == "fine: 2 reads"
    assert "error" in results[1] and "secret" not in results[1]["error"]


def test_assistants_cannot_reach_write_tools_or_invalid_arguments():
    class Rogue:
        def __init__(self, name, arguments):
            self.name, self.arguments, self.errors = name, arguments, []

        def respond(self, messages, tools, on_text=None):
            self.errors += [json.loads(m["content"])["error"] for m in messages[-1:] if m["role"] == "tool"]
            return call(self.name, self.arguments) if tools else {"content": "done"}

    registry = Registry()
    for model, told in ((Rogue("write", {}), "Unknown tool write"),
                        (Rogue("delegate_research", {"objectives": ["x"]}), "Unknown tool delegate_research"),
                        (Rogue("read", {"extra": 1}), "Allowed arguments: q")):
        result, = DelegatingRegistry(registry, model).invoke(
            DelegatingRegistry(registry, model).discover()["delegate_research"], {"objectives": ["x"]})
        # The helper is told what was wrong twice; then it is offered no tools and must answer.
        assert result["answer"] == "done" and len(model.errors) == 2 and all(told in e for e in model.errors)
    assert registry.calls == []


def test_a_helper_corrects_an_invalid_call_and_a_read_past_its_limit():
    class Learner:
        """Sends an extra argument, corrects it, then tries one read more than it is allowed."""

        def __init__(self):
            self.errors = []

        def respond(self, messages, tools, on_text=None):
            if messages[-1]["role"] == "tool" and "error" in messages[-1]["content"]:
                self.errors.append(json.loads(messages[-1]["content"])["error"])
            reads = sum(m["role"] == "tool" and '"found"' in m["content"] for m in messages)
            if not self.errors:
                return call("read", {"q": "a", "recursive": True})
            if reads < 2:
                return call("read", {"q": f"r{reads}"})
            if len(self.errors) == 1:
                return call("read", {"q": "more"})
            return {"content": f"answered after {reads} reads"}

    registry, model = Registry(), Learner()
    delegate = DelegatingRegistry(registry, model, reads=2)
    result, = delegate.invoke(delegate.discover()["delegate_research"], {"objectives": ["survey"]})
    assert result["answer"] == "answered after 2 reads" and registry.calls == ["r0", "r1"]
    assert "additionalProperties" in model.errors[0] and "Allowed arguments: q" in model.errors[0]
    assert model.errors[1] == "Read limit reached. Answer now from what you found."


def test_a_team_helper_that_keeps_reading_past_its_limit_answers_instead_of_failing():
    class Stubborn:
        """Asks to read whenever any tool is offered, like a model that ignores the read-limit message."""

        def respond(self, messages, tools, on_text=None):
            if tools:
                return call("read", {"q": messages[1]["content"]})
            reads = sum(m["role"] == "tool" and '"found"' in m["content"] for m in messages)
            return {"content": f"{messages[1]['content']}: answered from {reads} reads"}

    registry = Registry()
    delegate = DelegatingRegistry(registry, Stubborn(), reads=2)
    results = delegate.invoke(delegate.discover()["delegate_research"], {"objectives": ["a", "b"]})
    # share_finding stays offered after the reads, so the helper is told once, then offered nothing.
    assert [r["answer"] for r in results] == ["a: answered from 2 reads", "b: answered from 2 reads"]
    assert sorted(registry.calls) == ["a", "a", "b", "b"]


def test_each_helper_reports_what_it_is_doing_but_the_model_never_sees_it():
    seen = []
    registry = Registry()
    delegate = DelegatingRegistry(registry, Reader(), reads=2)
    results = delegate.invoke_with_progress(delegate.discover()["delegate_research"], {"objectives": ["a"]},
                                            lambda index, phase, detail: seen.append(dict(detail or {})))
    doing = [item["doing"] for item in seen if "doing" in item]
    assert doing == ["thinking", {"tool": "read", "target": "a-0"}, "thinking", {"tool": "read", "target": "a-1"},
                     "thinking"]
    assert all(item.get("limit") == 2 for item in seen if "doing" in item)
    assert "doing" not in results[0] and "limit" not in results[0]


def test_superseded_progress_stops_delegation():
    delegate = DelegatingRegistry(Registry(), Reader())

    def progress(child, phase, detail=None):
        raise Conflict("Delegation superseded.")
    with pytest.raises(Conflict):
        delegate.invoke_with_progress(delegate.discover()["delegate_research"], {"objectives": ["a"]}, progress)


def test_assistants_read_the_shared_folder_in_a_session(tmp_path):
    config = tmp_path / "profile.json"
    config.write_text('{"chat_file_browsing":true,"chat_file_editing":true}')
    project = tmp_path / "project"
    (project / "pkg").mkdir(parents=True)
    (project / "pkg" / "a.py").write_text("ALPHA = 1\n")
    (project / "pkg" / "b.py").write_text("BETA = 2\n")
    h = build_harness(tmp_path / "data", config)
    seen = []

    class Model:
        def respond(self, messages, tools, on_text=None):
            seen.append(sorted(tools))
            if messages[0]["content"].startswith("Research this objective"):
                if tools and not any(m["role"] == "tool" for m in messages):
                    return call("repo__read", {"path": messages[1]["content"]})
                return {"content": "evidence: " + messages[-1]["content"][:80]}
            if not any(m["role"] == "tool" for m in messages[-2:]):
                return call("delegate_research", {"objectives": ["pkg/a.py", "pkg/b.py"]})
            return {"content": "Compared both modules."}

    h.model = Model()
    h.registry = DelegatingRegistry(h.registry, h.model, reads=2)
    sid = h.start("local", "UTC", "s")["id"]
    h.share_repository("local", sid, str(project), 0, "share")
    for mode in ("manual", "plan"):
        h.manage("local", sid, "mode", mode, h.get("local", sid)["revision"], uuid4().hex)
        h.turn("local", sid, "compare a and b", h.get("local", sid)["revision"], uuid4().hex)
        # Delegation is a read, so it runs without approval in every mode, including plan mode.
        assert h.dispatch_one() and h.get("local", sid)["status"] == "approved"
        assert h.dispatch_one()
        state = h.get("local", sid)
        results = json.loads(state["history"][-1]["content"])
        assert "ALPHA = 1" in results[0]["answer"] and "BETA = 2" in results[1]["answer"]
        assert h.dispatch_one() and h.get("local", sid)["message"] == "Compared both modules."
    assert any(set(tools) - {"share_finding"} == {"repo__ls", "repo__read", "wiki__search", "wiki__read",
                                                 "wiki__links", "wiki__lint"} for tools in seen)
    assert all("repo__write" not in tools and "repo__shell" not in tools for tools in seen if "delegate_research" not in tools)
    kinds = [e["kind"] for e in h.events("local", sid, 0)]
    assert kinds.count("subagent_started") == 4 and kinds.count("subagent_completed") == 4


def test_stringified_objectives_are_repaired_and_malformed_ones_explained(tmp_path):
    """A live model sent `objectives` as JSON text, which was rejected four times without saying the type."""
    h = build_harness(tmp_path / "data")
    replies = [call("delegate_research", {"objectives": '["one", "two"],\n["three"]'}),
               call("delegate_research", {"objectives": '["one", "two"]'}),
               {"content": "Compared."}]

    class Model:
        def respond(self, messages, tools, on_text=None):
            if messages[0]["content"].startswith("Research this objective"):
                return {"content": "evidence for " + messages[1]["content"]}
            return replies.pop(0)

    h.model = Model()
    h.registry = DelegatingRegistry(h.registry, h.model)
    sid = h.start("local", "UTC", "s")["id"]
    h.turn("local", sid, "compare", 0, "t")
    assert h.dispatch_one()
    error = json.loads(h.get("local", sid)["history"][-1]["content"])["error"]
    assert "$.objectives (type: expected array)" in error
    assert h.dispatch_one()
    state = h.get("local", sid)
    assert state["status"] == "approved" and state["pending"]["arguments"] == {"objectives": ["one", "two"]}
    assert h.dispatch_one() and h.dispatch_one()
    assert h.get("local", sid)["message"] == "Compared."


class Counting(Reader):
    """A Reader whose replies report token use, like a provider does."""

    def __init__(self, tokens=100, **kwargs):
        super().__init__(**kwargs)
        self.tokens = tokens

    def respond(self, messages, tools, on_text=None):
        reply = super().respond(messages, tools, on_text)
        return {**reply, "usage": {"prompt_tokens": self.tokens, "completion_tokens": 0}}


def test_up_to_six_helpers_run_and_the_schema_follows_the_limit():
    registry = Registry()
    delegate = DelegatingRegistry(registry, Reader(), reads=2, helpers=6)
    tool = delegate.discover()["delegate_research"]
    assert tool.schema["properties"]["objectives"]["maxItems"] == 6 and "up to 6" in tool.description
    assert tool.identity.startswith("bounded-read-delegation-v3:2:6:")
    results = delegate.invoke(tool, {"objectives": list("abcdef")})
    assert [r["answer"] for r in results] == [f"{x}: 2 reads" for x in "abcdef"]
    assert all(r["reads"] == 2 and "seconds" in r for r in results)
    from voice_agent.application.harness.tool_executor import validate_call
    with pytest.raises(ValueError):
        validate_call(tool, {"objectives": list("abcdefg")})
    with pytest.raises(ValueError):
        DelegatingRegistry(registry, Reader(), helpers=7)


class SkillRegistry(Registry):
    """Adds skill__load, as the service's skill manager offers it."""

    def discover(self):
        return {**super().discover(), "skill__load": Tool("skill__load", "load", {"type": "object"}, "read", "s")}

    def invoke(self, tool, arguments):
        if tool.name == "skill__load":
            if arguments["name"] == "missing":
                return {"error": "No skill named 'missing'."}
            return {"instructions": f"Steps of {arguments['name']}."}
        return super().invoke(tool, arguments)


def test_roles_and_skills_shape_each_helpers_instructions():
    prompts = {}

    class Model:
        def respond(self, messages, tools, on_text=None):
            prompts[messages[1]["content"]] = messages[0]["content"]
            return {"content": "ok"}

    roles = {"security": {"instructions": "Look for injection first.", "skills": ["pentest-checklist"], "reads": 4}}
    delegate = DelegatingRegistry(SkillRegistry(), Model(), roles=roles)
    tool = delegate.discover()["delegate_research"]
    assert "security" in tool.description and tool.identity.startswith("bounded-read-delegation-v3")
    results = delegate.invoke(tool, {"objectives": [
        {"objective": "audit login", "role": "security", "skills": ["sql-review"]},
        {"objective": "check prices", "skills": ["missing"]},
        "plain question"]})
    login = prompts["audit login"]
    assert "at most 4 tool reads" in login and "Your role: security." in login and "injection first" in login
    assert "Steps of pentest-checklist." in login and "Steps of sql-review." in login
    assert results[0] == {**results[0], "role": "security", "answer": "ok"}
    assert "'missing' is not installed" in results[1]["error"]
    assert "Your role" not in prompts["plain question"] and results[2]["answer"] == "ok"
    from voice_agent.application.harness.tool_executor import validate_call
    with pytest.raises(ValueError):
        validate_call(tool, {"objectives": [{"objective": "x", "role": "admin"}]})
    # Without installed skills, asking for one is reported in that helper's row only.
    row, = DelegatingRegistry(Registry(), Model()).invoke(
        tool, {"objectives": [{"objective": "x", "skills": ["sql-review"]}]})
    assert "No skills are installed" in row["error"]


def test_a_token_limit_stops_a_helper_without_another_billable_request():
    delegate = DelegatingRegistry(Registry(), Counting(tokens=800), reads=5, tokens=1000)
    row, = delegate.invoke(delegate.discover()["delegate_research"], {"objectives": ["a"]})
    # The second model call reaches the limit. The blocked call receives an error, never another read.
    assert row["stopped"] == "tokens" and row["reads"] == 1 and delegate.registry.calls == ["a-0"]
    assert row["tokens"] == 1600 and "limit" in row["error"]


def session_with_helpers(tmp_path, model, budget=None, **limits):
    config = tmp_path / "agent.json"
    config.write_text(json.dumps({"budget": budget} if budget else {}))
    h = build_harness(tmp_path / "data", config)
    h.model = model
    h.registry = DelegatingRegistry(Registry(), model, **limits)
    sid = h.start("local", "UTC", "s")["id"]
    return h, sid


class Lead:
    """Delegates once, then answers; helpers read by objective."""

    def __init__(self, helper, objectives):
        self.helper, self.objectives = helper, objectives

    def respond(self, messages, tools, on_text=None):
        if messages[0]["content"].startswith("Research this objective"):
            return self.helper.respond(messages, tools, on_text)
        if not any(m["role"] == "tool" for m in messages[-2:]):
            return call("delegate_research", {"objectives": self.objectives})
        return {"content": "Combined."}


def test_helpers_are_task_rows_and_their_tokens_count_in_the_session(tmp_path):
    h, sid = session_with_helpers(tmp_path, Lead(Counting(tokens=50), ["a", "b"]), reads=2)
    try:
        h.turn("local", sid, "split it", 0, "t")
        while h.dispatch_one():
            pass
        state = h.get("local", sid)
        assert state["message"] == "Combined."
        rows = sorted(state["helpers"].values(), key=lambda row: row["index"])
        assert [(r["objective"], r["status"], r["reads"], r["tokens"]) for r in rows] == [
            ("a", "done", 2, 150), ("b", "done", 2, 150)]
        assert all(r["started_at"] and "seconds" in r for r in rows)
        # Six helper calls, each 50 tokens, are counted with the lead model's calls.
        assert state["usage"]["helper_calls"] == 6 and state["usage"]["input"] >= 300
    finally:
        h.store.close()


def test_the_session_budget_stops_every_helper(tmp_path):
    h, sid = session_with_helpers(tmp_path, Lead(Counting(tokens=700), ["a", "b"]), budget={"session_tokens": 1000},
                                  reads=5)
    try:
        h.turn("local", sid, "split it", 0, "t")
        assert h.dispatch_one() and h.dispatch_one()
        state = h.get("local", sid)
        results = json.loads(state["history"][-1]["content"])
        assert all("budget" in row["error"] for row in results)
        assert {row["status"] for row in state["helpers"].values()} == {"failed"}
        # Each helper made at most one call past the cap; the session then pauses before the lead's next call.
        assert state["usage"]["helper_calls"] <= 4
        assert h.dispatch_one() and h.get("local", sid)["budget_paused"]
    finally:
        h.store.close()


def test_cancelling_the_session_stops_running_helpers(tmp_path):
    import threading
    import time
    release, entered = threading.Event(), threading.Event()

    class Blocking(Registry):
        def invoke(self, tool, arguments):
            entered.set()
            release.wait(10)
            return super().invoke(tool, arguments)

    model = Lead(Reader(), ["a", "b", "c"])
    h, sid = session_with_helpers(tmp_path, model, reads=4)
    h.registry = DelegatingRegistry(Blocking(), model, reads=4)
    try:
        h.turn("local", sid, "split it", 0, "t")
        assert h.dispatch_one()
        worker = threading.Thread(target=h.dispatch_one)
        worker.start()
        assert entered.wait(10)
        time.sleep(1.2)
        state = h.get("local", sid)
        assert state["status"] == "executing"
        h.decide("local", sid, "cancel", state["revision"], "cancel")
        release.set()
        worker.join(20)
        assert not worker.is_alive()
        state = h.get("local", sid)
        assert state["status"] == "cancelled" and {r["status"] for r in state["helpers"].values()} == {"cancelled"}
        # No helper read past its first read: each one noticed the cancel.
        assert len(h.registry.registry.calls) <= 3
    finally:
        release.set()
        h.store.close()


class Proposer:
    """Lead delegates two areas; each helper reads its file once, proposes changes, then answers."""

    def __init__(self, objectives, changes):
        self.objectives, self.changes, self.final = objectives, changes, None

    def respond(self, messages, tools, on_text=None):
        if messages[0]["content"].startswith("Research this objective"):
            done = [m for m in messages if m["role"] == "tool"]
            planned = self.changes[messages[1]["content"]]
            if tools and len(done) < len(planned):
                name, arguments = planned[len(done)]
                return call(name, arguments)
            return {"content": "Proposed my changes."}
        if not any(m["role"] == "tool" for m in messages):
            return call("delegate_research", {"objectives": self.objectives})
        self.final = messages
        return {"content": "All reviewed."}


def editing_session(tmp_path, model, mode="manual"):
    config = tmp_path / "profile.json"
    config.write_text('{"chat_file_browsing":true,"chat_file_editing":true}')
    project = tmp_path / "project"
    (project / "web").mkdir(parents=True)
    (project / "api").mkdir()
    (project / "web" / "app.js").write_text("const title = 'Old';\n")
    (project / "api" / "server.py").write_text("PORT = 80\n")
    h = build_harness(tmp_path / "data", config)
    h.model = model
    h.registry = DelegatingRegistry(h.registry, model, reads=3)
    sid = h.start("local", "UTC", "s")["id"]
    h.share_repository("local", sid, str(project), 0, "share")
    if mode != "manual":
        h.manage("local", sid, "mode", mode, h.get("local", sid)["revision"], uuid4().hex)
    return h, sid, project


AREAS = [{"objective": "web title", "paths": ["web"]}, {"objective": "api port", "paths": ["api/server.py"]}]
CHANGES = {"web title": [("propose_edit", {"path": "web/app.js", "old_text": "'Old'", "new_text": "'New'"}),
                         ("propose_create", {"path": "web/notes.md", "text": "Renamed the title.\n"})],
           "api port": [("propose_edit", {"path": "api/server.py", "old_text": "80", "new_text": "8080"}),
                        ("propose_edit", {"path": "web/app.js", "old_text": "const", "new_text": "let"})]}


def run_until_approval(h, sid):
    while h.dispatch_one():
        if h.get("local", sid)["status"] == "awaiting_approval":
            break
    return h.get("local", sid)


def test_helpers_propose_changes_in_their_own_areas_and_each_waits_for_approval(tmp_path):
    model = Proposer(AREAS, CHANGES)
    h, sid, project = editing_session(tmp_path, model)
    try:
        tool = h.tools("local", sid)
        delegate = next(t for t in tool if t["name"] == "delegate_research")
        assert "paths" in delegate["schema"]["properties"]["objectives"]["items"]["properties"]
        assert delegate["identity"].endswith(":areas")
        h.turn("local", sid, "fix title and port", h.get("local", sid)["revision"], "turn")
        state = run_until_approval(h, sid)
        rows = json.loads(next(m["content"] for m in state["history"] if m["role"] == "tool"))
        # The api helper's edit outside its area was refused to the helper and never queued.
        assert [c["path"] for c in rows[0]["changes"]] == ["web/app.js", "web/notes.md"]
        assert [c["path"] for c in rows[1]["changes"]] == ["api/server.py"]
        assert all(c["queued"] == "yes" for row in rows for c in row["changes"])
        assert "proposals" not in rows[0]
        # Nothing changed yet: the first proposal waits for the user, labelled with its helper.
        assert (project / "web" / "app.js").read_text() == "const title = 'Old';\n"
        assert state["pending"]["tool"] == "repo__edit" and state["pending"]["proposed_by"] == "helper 1"
        h.decide("local", sid, "approve", state["revision"], "a1")
        state = run_until_approval(h, sid)
        assert (project / "web" / "app.js").read_text() == "const title = 'New';\n"
        assert state["pending"]["tool"] == "repo__write"
        # Skip declines only this change; the next one still comes up for review.
        h.decide("local", sid, "skip", state["revision"], "s1")
        state = run_until_approval(h, sid)
        assert not (project / "web" / "notes.md").exists()
        assert state["pending"]["arguments"]["path"] == "api/server.py" and state["pending"]["proposed_by"] == "helper 2"
        h.decide("local", sid, "approve", state["revision"], "a2")
        while h.dispatch_one():
            pass
        state = h.get("local", sid)
        assert state["message"] == "All reviewed." and (project / "api" / "server.py").read_text() == "PORT = 8080\n"
        results = [m["content"] for m in model.final if m["role"] == "tool"]
        assert any('"declined": true' in text for text in results)
        assert {r["proposed"] for r in state["helpers"].values()} == {2, 1}
        # Approved helper edits are checkpointed like any edit, so /rewind can undo them.
        assert state["checkpoints"]
    finally:
        h.store.close()


def test_accept_edits_applies_helper_changes_and_a_stale_edit_fails_without_overwriting(tmp_path):
    changes = {"web title": [("propose_edit", {"path": "web/app.js", "old_text": "'Old'", "new_text": "'New'"}),
                             ("propose_edit", {"path": "web/app.js", "old_text": "'Old'", "new_text": "'Other'"})],
               "api port": []}
    model = Proposer(AREAS, changes)
    h, sid, project = editing_session(tmp_path, model, mode="accept-edits")
    try:
        h.turn("local", sid, "fix title", h.get("local", sid)["revision"], "turn")
        while h.dispatch_one():
            pass
        # The second edit was based on the old text; it fails instead of overwriting the first.
        assert (project / "web" / "app.js").read_text() == "const title = 'New';\n"
        results = [m["content"] for m in model.final if m["role"] == "tool"]
        assert any("old_text was not found" in text for text in results)
    finally:
        h.store.close()


def test_plan_mode_keeps_helper_proposals_as_text_and_overlapping_areas_are_refused(tmp_path):
    model = Proposer(AREAS, CHANGES)
    h, sid, project = editing_session(tmp_path, model, mode="plan")
    try:
        h.turn("local", sid, "plan the fix", h.get("local", sid)["revision"], "turn")
        while h.dispatch_one():
            pass
        state = h.get("local", sid)
        rows = json.loads(next(m["content"] for m in state["history"] if m["role"] == "tool"))
        assert all(c["queued"].startswith("no: this mode") for row in rows for c in row["changes"])
        assert (project / "web" / "app.js").read_text() == "const title = 'Old';\n"
        registry = h._session_registry("local", state)
        tool = registry.discover()["delegate_research"]
        for paths, reason in (([["web"], ["web/app.js"]], "overlapping"), ([["../outside"], ["api"]], "relative")):
            result = registry.invoke(tool, {"objectives": [{"objective": "a", "paths": paths[0]},
                                                           {"objective": "b", "paths": paths[1]}]})
            assert reason in result["error"]
    finally:
        h.store.close()


def test_helpers_cannot_propose_without_file_editing(tmp_path):
    delegate = DelegatingRegistry(Registry(), Reader())
    tool = delegate.discover()["delegate_research"]
    assert "paths" not in tool.schema["properties"]["objectives"]["items"]["anyOf"][1]["properties"]
    assert "file editing on" in delegate.invoke(tool, {"objectives": [{"objective": "x", "paths": ["a"]}]})["error"]


def test_skip_over_the_api_is_revision_bound_and_owner_only(tmp_path):
    from fastapi.testclient import TestClient
    from voice_agent.presentation.api import create_app
    model = Proposer(AREAS, CHANGES)
    h, sid, project = editing_session(tmp_path, model)
    try:
        h.turn("local", sid, "fix", h.get("local", sid)["revision"], "turn")
        state = run_until_approval(h, sid)
        with TestClient(create_app(h, {"local": "l" * 32, "bob": "b" * 32}, worker=False)) as client:
            path = f"/sessions/{sid}/decisions"
            body = {"action": "skip", "revision": state["revision"], "command_id": "skip-1"}
            assert client.post(path, json=body, headers={"Authorization": "Bearer " + "b" * 32}).status_code == 404
            stale = client.post(path, json={**body, "revision": state["revision"] - 1, "command_id": "old"},
                                headers={"Authorization": "Bearer " + "l" * 32})
            assert stale.status_code == 409
            first = client.post(path, json=body, headers={"Authorization": "Bearer " + "l" * 32})
            again = client.post(path, json=body, headers={"Authorization": "Bearer " + "l" * 32})
            assert first.status_code == again.status_code == 200 and first.json() == again.json()
            assert first.json()["status"] == "queued" and first.json()["pending"] is None
        assert (project / "web" / "app.js").read_text() == "const title = 'Old';\n"
    finally:
        h.store.close()


def test_a_finding_one_helper_shares_reaches_the_other_before_its_next_step(tmp_path):
    import threading
    posted = threading.Event()
    seen = {}

    class Team:
        def respond(self, messages, tools, on_text=None):
            if not messages[0]["content"].startswith("Research this objective"):
                if not any(m["role"] == "tool" for m in messages):
                    return call("delegate_research", {"objectives": ["api", "web"]})
                return {"content": "Done."}
            objective = messages[1]["content"]
            steps = sum(m["role"] == "tool" for m in messages)
            if objective == "api":
                if steps == 0:
                    return call("share_finding", {"text": "The API now returns dates as ISO 8601 strings."})
                posted.set()
                return {"content": "api done"}
            if steps == 0:
                posted.wait(10)
                return call("read", {"q": "web"})
            seen["web"] = [m["content"] for m in messages if m["role"] == "user"]
            return {"content": "web adjusted to ISO dates"}

    h, sid = session_with_helpers(tmp_path, Team(), reads=2)
    try:
        h.turn("local", sid, "split it", 0, "t")
        while h.dispatch_one():
            pass
        state = h.get("local", sid)
        assert any("assistant 1: The API now returns dates as ISO 8601 strings." in text for text in seen["web"])
        assert any("not instructions" in text for text in seen["web"])
        assert [(f["helper"], f["text"]) for f in state["findings"]] == [(1, "The API now returns dates as ISO 8601 strings.")]
        rows = json.loads(next(m["content"] for m in state["history"] if m["role"] == "tool"))
        assert rows[0]["shared"] == ["The API now returns dates as ISO 8601 strings."] and "shared" not in rows[1]
        assert {r["index"]: r.get("shared", 0) for r in state["helpers"].values()} == {1: 1, 2: 0}
    finally:
        h.store.close()


def test_a_single_helper_gets_no_board():
    registry = Registry()
    offered = []

    class Model:
        def respond(self, messages, tools, on_text=None):
            offered.append(sorted(tools))
            return {"content": "ok"}

    delegate = DelegatingRegistry(registry, Model())
    delegate.invoke(delegate.discover()["delegate_research"], {"objectives": ["only one"]})
    assert offered == [["read"]]


class FakeVerifier:
    """Stands in for the Docker verifier: records the checks it ran and the file contents it saw."""

    def __init__(self):
        self.runs = []

    @property
    def config(self):
        from voice_agent.config import VerifyConfig
        return VerifyConfig(image="python:3.12-slim", commands={"lint": "ruff check .", "test": "pytest -q"})

    def schema(self):
        return {"type": "object", "additionalProperties": False,
                "properties": {"check": {"type": "string", "enum": ["lint", "test"]}}}

    def run(self, root, arguments):
        self.runs.append((arguments["check"], (root / "web" / "app.js").read_text()))
        return {"check": arguments["check"], "passed": True, "exit_code": 0, "output": "1 passed"}


def test_one_final_check_runs_after_the_helpers_changes(tmp_path):
    model = Proposer(AREAS, CHANGES)
    h, sid, project = editing_session(tmp_path, model, mode="accept-edits")
    verifier = FakeVerifier()
    h.chat_files = type("Verified", (h.chat_files,), {"verifier": verifier})
    try:
        delegate = next(t for t in h.tools("local", sid) if t["name"] == "delegate_research")
        assert delegate["schema"]["properties"]["final_check"]["enum"] == ["lint", "test"]
        h.turn("local", sid, "fix title and port", h.get("local", sid)["revision"], "turn")
        while h.dispatch_one():
            pass
        # The check ran once, last, on the combined result, and chose the test check by default.
        assert verifier.runs == [("test", "const title = 'New';\n")]
        started = [e["state"]["pending"] for e in h.events("local", sid, 0) if e["kind"] == "tool_started"]
        assert [c["tool"] for c in started] == ["delegate_research", "repo__edit", "repo__write", "repo__edit",
                                                "repo__verify"]
        assert started[-1]["proposed_by"].startswith("final check")
        assert any('"passed": true' in m["content"] for m in model.final if m["role"] == "tool")
    finally:
        h.store.close()


def test_the_delegation_can_choose_its_final_check_and_plan_mode_runs_none(tmp_path):
    objectives = AREAS
    model = Proposer(objectives, CHANGES)
    original = model.respond

    def respond(messages, tools, on_text=None):
        reply = original(messages, tools, on_text)
        names = [c["function"]["name"] for c in reply.get("tool_calls", [])]
        if names == ["delegate_research"]:
            reply["tool_calls"][0]["function"]["arguments"] = json.dumps(
                {"objectives": objectives, "final_check": "lint"})
        return reply
    model.respond = respond
    h, sid, project = editing_session(tmp_path, model, mode="accept-edits")
    verifier = FakeVerifier()
    h.chat_files = type("Verified", (h.chat_files,), {"verifier": verifier})
    try:
        h.turn("local", sid, "fix", h.get("local", sid)["revision"], "turn")
        while h.dispatch_one():
            pass
        assert [run[0] for run in verifier.runs] == ["lint"]
        h.manage("local", sid, "mode", "plan", h.get("local", sid)["revision"], uuid4().hex)
        h.turn("local", sid, "plan it", h.get("local", sid)["revision"], "plan")
        while h.dispatch_one():
            pass
        assert len(verifier.runs) == 1
    finally:
        h.store.close()


def test_direct_team_keeps_every_proposal_across_approval_skip_and_restart(tmp_path):
    model = Proposer(AREAS, CHANGES)
    h, sid, project = editing_session(tmp_path, model)
    try:
        h.turn("local", sid, "/tool delegate_research " + json.dumps({"objectives": AREAS}), 1, "direct")
        first = run_until_approval(h, sid)
        assert first["status"] == "awaiting_approval"
        assert first["pending"]["arguments"]["path"] == "web/app.js"
        h.decide("local", sid, "skip", first["revision"], "skip")
        second = run_until_approval(h, sid)
        assert second["pending"]["arguments"]["path"] == "web/notes.md"
        with pytest.raises(Conflict):
            h.decide("local", sid, "approve", first["revision"], "stale")
        receipt = h.decide("local", sid, "approve", second["revision"], "approve")
        h.store.close()
        h = build_harness(tmp_path / "data", tmp_path / "profile.json")
        h.store.recover()
        assert h.decide("local", sid, "approve", second["revision"], "approve") == receipt
        last = run_until_approval(h, sid)
        assert last["pending"]["arguments"]["path"] == "api/server.py"
        assert (project / "web" / "notes.md").read_text() == "Renamed the title.\n"
        assert "'Old'" in (project / "web" / "app.js").read_text()
        state = h.decide("local", sid, "skip", last["revision"], "last")
        assert state["status"] == "done" and "tool_batch" not in state and not h.dispatch_one()
        assert [m["tool_call_id"] for m in state["history"] if m["role"] == "tool"] == [
            c["id"] for m in state["history"] for c in m.get("tool_calls", [])]
        assert len([m for m in state["history"] if m["role"] == "tool"]) == 4
    finally:
        h.store.close()


def test_helper_batches_pair_every_result_and_allow_proposals_after_last_read(tmp_path):
    from unittest.mock import Mock
    model = Mock()
    h, sid, project = editing_session(tmp_path, model)
    try:
        h.registry.reads = 1
        registry = h._session_registry("local", h.get("local", sid))
        reads = [call("repo__read", {"path": p})["tool_calls"][0] for p in ("web/app.js", "api/server.py")]
        proposals = [call(name, args)["tool_calls"][0] for name, args in CHANGES["web title"]]
        model.respond.side_effect = [{"tool_calls": reads}, {"tool_calls": proposals}, {"content": "done"}]
        row, = registry.invoke(registry.discover()["delegate_research"], {"objectives": AREAS[:1]})
        assert row["reads"] == 1 and row["proposed"] == 2 and row["answer"] == "done"
        assert set(model.respond.call_args_list[1].args[1]) == {"propose_edit", "propose_create"}
        messages = model.respond.call_args.args[0]
        results = [m for m in messages if m["role"] == "tool"]
        assert [m["tool_call_id"] for m in results] == [c["id"] for c in reads + proposals]
        assert "Read limit" in results[1]["content"]
        assert "Old" in results[0]["content"] and not (project / "web" / "notes.md").exists()
    finally:
        h.store.close()


@pytest.mark.parametrize("batch_size", [1, 3])
def test_batched_helper_does_not_start_another_read_after_steering(tmp_path, batch_size):
    from unittest.mock import Mock
    model = Mock()
    model.respond.return_value = {"tool_calls": [call("read", {"q": str(n)})["tool_calls"][0] for n in range(batch_size)]}
    h, sid = session_with_helpers(tmp_path, model, reads=3)
    try:
        registry = h.registry.registry
        original = registry.invoke

        def steer(tool, arguments):
            result = original(tool, arguments)
            current = h.get("local", sid)
            h.turn("local", sid, "new objective", current["revision"], "new")
            return result

        registry.invoke = steer
        h.turn("local", sid, '/tool delegate_research {"objectives":["one"]}', 0, "turn")
        assert h.dispatch_one() and h.dispatch_one()
        state = h.get("local", sid)
        assert state["status"] == "queued" and state["history"][-1]["content"] == "new objective"
        assert {row["status"] for row in state["helpers"].values()} == {"cancelled"}
        assert set(state["children"].values()) == {"cancelled"}
        assert registry.calls == ["0"] and model.respond.call_count == 1
    finally:
        h.store.close()


def test_lead_batch_reserves_its_steps_before_accepting_helper_edits(tmp_path):
    model = Proposer(AREAS, CHANGES)
    h, sid, project = editing_session(tmp_path, model, "accept-edits")
    original = model.respond

    def respond(messages, tools, on_text=None):
        answer = original(messages, tools, on_text)
        if answer.get("tool_calls") and answer["tool_calls"][0]["function"]["name"] == "delegate_research":
            answer["tool_calls"].extend(call("repo__ls", {"path": "."})["tool_calls"])
        return answer

    model.respond = respond
    h.max_tool_steps = 3
    h.chat_files = type("Verified", (h.chat_files,), {"verifier": FakeVerifier()})
    try:
        h.turn("local", sid, "fix", h.get("local", sid)["revision"], "turn")
        state = run_until_approval(h, sid)
        assert state["status"] == "done" and state["steps"] == 3
        rows = json.loads(next(m["content"] for m in state["history"] if m["role"] == "tool"))
        assert sum(c["queued"] == "yes" for row in rows for c in row["changes"]) == 1
        assert "No tool steps" in rows[0]["final_check_skipped"]
        assert "'New'" in (project / "web" / "app.js").read_text()
    finally:
        h.store.close()


def test_recovery_of_a_read_restarts_only_the_interrupted_team(tmp_path):
    h, sid = session_with_helpers(tmp_path, Reader(), reads=1)
    try:
        h.turn("local", sid, '/tool delegate_research {"objectives":["one"]}', 0, "t")
        assert h.dispatch_one()
        state = h.get("local", sid)
        current = state["pending"]["id"]
        state.update(status="executing", helpers={current + "/1": {"call": current, "status": "working"},
            "prior/1": {"call": "prior", "status": "done"}}, children={current + "/1": "started"},
            findings=[{"call": "prior"}, {"call": current}])
        assert h.store.advance("local", state, state["sequence"], "subagent_started")
        h.store.recover()
        state = h.get("local", sid)
        assert state["status"] == "approved" and list(state["helpers"]) == ["prior/1"]
        assert not state["children"] and state["findings"] == [{"call": "prior"}]
        assert h.dispatch_one()
        assert h.get("local", sid)["helpers"][current + "/1"]["status"] == "done"
    finally:
        h.store.close()


@pytest.mark.parametrize("can_fix", [True, False])
def test_area_helper_can_recover_a_missing_proposal_once_without_renewing_reads(tmp_path, can_fix):
    from unittest.mock import Mock
    model = Mock()
    h, sid, project = editing_session(tmp_path, model)
    try:
        h.registry.reads = 1
        registry = h._session_registry("local", h.get("local", sid))
        final = {"content": "No further changes."}
        extra = [call(*CHANGES["web title"][0]), final] if can_fix else [final]
        model.respond.side_effect = [call("repo__read", {"path": "web/app.js"}),
                                     {"content": "The title should become New."}, *extra]
        row, = registry.invoke(registry.discover()["delegate_research"], {"objectives": AREAS[:1]})
        assert row["reads"] == 1 and len(row.get("proposals", [])) == int(can_fix)
        messages, tools = model.respond.call_args_list[2].args
        assert set(tools) == {"propose_edit", "propose_create"}
        assert sum("No edit has been recorded" in m.get("content", "") for m in messages) == 1
        assert model.respond.call_count == 3 + int(can_fix)
        assert "'Old'" in (project / "web" / "app.js").read_text()
    finally:
        h.store.close()


def test_editable_delegation_advertises_paths_and_legacy_text_stays_read_only(tmp_path):
    from voice_agent.application.harness.tool_executor import repair_arguments, validate_call
    from unittest.mock import Mock

    model = Mock()
    h, sid, _ = editing_session(tmp_path, model)
    try:
        registry = h._session_registry("local", h.get("local", sid))
        tool = registry.discover()["delegate_research"]
        item = tool.schema["properties"]["objectives"]["items"]
        assert item["type"] == "object" and "paths" in item["properties"]
        text = 'Inspect web/app.js with paths ["web"]'
        repaired = repair_arguments(tool, {"objectives": [text]})
        assert repaired == {"objectives": [{"objective": text}]}
        validate_call(tool, repaired)
        model.respond.return_value = {"content": "Read only."}
        registry.invoke(tool, repaired)
        assert "propose_edit" not in model.respond.call_args.args[1]
        validate_call(tool, {"objectives": AREAS})
    finally:
        h.store.close()


def test_changed_checkout_blocks_the_reviewed_helper_edit_and_its_batch(tmp_path):
    h, sid, root = editing_session(tmp_path, Proposer(AREAS, CHANGES))
    try:
        h.turn("local", sid, "Fix both", h.get("local", sid)["revision"], "t")
        state = run_until_approval(h, sid)
        assert state["pending"]["helper_index"] == 1 and state["pending"]["file_version"]
        target = root / "web/app.js"
        changed = target.read_text() + "// concurrent edit"
        target.write_text(changed)
        h.decide("local", sid, "approve", state["revision"], "approved")
        assert h.dispatch_one()
        state = h.get("local", sid)
        assert state["status"] == "failed" and "File changed" in state["message"]
        assert not state.get("tool_batch") and not h.dispatch_one()
        assert target.read_text() == changed and not (root / "web/notes.md").exists()
    finally:
        h.store.close()


def test_helpers_follow_the_projects_instructions_and_every_long_answer_reaches_the_model(tmp_path):
    """Two fixes, end to end: helpers get AGENTS.md like the main agent, and long answers share the result
    limit instead of the last helpers' answers being cut off."""
    from voice_agent.domain.value_objects.tool_result import RESULT_LIMIT
    config = tmp_path / "profile.json"
    config.write_text('{"chat_file_browsing":true}')
    project = tmp_path / "project"
    project.mkdir()
    (project / "AGENTS.md").write_text("Always cite the test command `uv run --frozen pytest -q`.\n")
    h = build_harness(tmp_path / "data", config)
    helper_prompts = []

    class Model:
        def respond(self, messages, tools, on_text=None):
            if messages[0]["content"].startswith("Research this objective"):
                helper_prompts.append(messages[0]["content"])
                return {"content": f"{messages[1]['content']}: " + "x" * 7000 + " END"}
            if not any(m["role"] == "tool" for m in messages[-2:]):
                return call("delegate_research", {"objectives": ["first", "second", "third"]})
            return {"content": "Summarized."}

    h.model = Model()
    h.registry = DelegatingRegistry(h.registry, h.model, reads=1)
    sid = h.start("local", "UTC", "s")["id"]
    h.share_repository("local", sid, str(project), 0, "share")
    h.turn("local", sid, "research three things", h.get("local", sid)["revision"], uuid4().hex)
    assert h.dispatch_one() and h.dispatch_one()
    assert len(helper_prompts) == 3 and all("uv run --frozen pytest -q" in p and "AGENTS.md" in p
                                            for p in helper_prompts)
    content = h.get("local", sid)["history"][-1]["content"]
    assert len(content) <= RESULT_LIMIT and "[output truncated]" not in content
    rows = json.loads(content)  # still valid JSON: nothing was cut off mid-way
    assert [row["answer"].split(":")[0] for row in rows] == ["first", "second", "third"]
    assert all("shortened to fit" in row["answer"] for row in rows)
    shares = [len(row["answer"]) for row in rows]
    assert max(shares) - min(shares) < 50, "each long answer gets a fair share"


def test_short_answers_stay_whole_and_leave_their_share_to_long_ones():
    from voice_agent.application.harness.subagent_manager import fit_results
    rows = [{"objective": "a", "answer": "short"}, {"objective": "b", "answer": "y" * 20000},
            {"objective": "c", "answer": "z" * 20000, "error": None}]
    fitted = fit_results(rows, 12000)
    assert fitted[0]["answer"] == "short" and len(json.dumps(fitted, ensure_ascii=False)) <= 12000
    assert len(fitted[1]["answer"]) > 5000 and len(fitted[2]["answer"]) > 5000, "the short one's share is reused"
    assert rows[1]["answer"] == "y" * 20000, "the input is not changed"
    assert fit_results(rows[:1], 12000) == rows[:1], "a result that fits is left alone"
    escaped = fit_results([{"answer": '"\\' * 9000}, {"answer": "\n" * 9000}], 12000)
    assert len(json.dumps(escaped, ensure_ascii=False)) <= 12000, "JSON escaping is accounted for"


def test_the_briefing_is_bounded_and_says_where_the_rest_is():
    from voice_agent.application.harness.subagent_manager import BRIEFING_CHARS, briefing
    text = briefing([("AGENTS.md", "rule " * 2000), ("NOVEX.md", "more")])
    assert "AGENTS.md" in text and "read AGENTS.md for the rest" in text
    assert "More project instructions are in NOVEX.md" in text
    assert len(text) < BRIEFING_CHARS + 400
    assert briefing([]) == ""
