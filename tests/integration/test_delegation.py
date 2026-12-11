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
        if tools:
            assert set(tools) == {"read"}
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
        DelegatingRegistry(registry, Reader(), reads=9)


def test_one_failed_assistant_does_not_lose_the_others():
    registry = Registry()
    delegate = DelegatingRegistry(registry, Reader(lambda objective, step: objective), reads=2)
    results = delegate.invoke(delegate.discover()["delegate_research"], {"objectives": ["ok", "boom", "fine"]})
    assert results[0]["answer"] == "ok: 2 reads" and results[2]["answer"] == "fine: 2 reads"
    assert "error" in results[1] and "secret" not in results[1]["error"]


def test_assistants_cannot_reach_write_tools_or_invalid_arguments():
    class Rogue:
        def __init__(self, name, arguments):
            self.name, self.arguments = name, arguments

        def respond(self, messages, tools, on_text=None):
            return call(self.name, self.arguments) if tools else {"content": "done"}

    registry = Registry()
    for model in (Rogue("write", {}), Rogue("delegate_research", {"objectives": ["x"]}), Rogue("read", {"extra": 1})):
        result, = DelegatingRegistry(registry, model).invoke(
            DelegatingRegistry(registry, model).discover()["delegate_research"], {"objectives": ["x"]})
        assert "error" in result
    assert registry.calls == []


def test_superseded_progress_stops_delegation():
    delegate = DelegatingRegistry(Registry(), Reader())

    def progress(child, phase):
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
    assert ["repo__ls", "repo__read"] in seen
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
