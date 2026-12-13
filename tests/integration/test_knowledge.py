"""Regression scenarios for scoped wiki discovery, source checks, context and reviewed writes."""
from hashlib import sha256
import json
import os
from unittest.mock import Mock
from uuid import uuid4

import pytest

from voice_agent.application.harness.permission_modes import standing_approval
from voice_agent.application.harness.retrieval import SEARCH, page, shortlist
from voice_agent.application.harness.skill_manager import SkillManager
from voice_agent.application.ports import Tool
from voice_agent.bootstrap import build_harness
from voice_agent.domain import Conflict
from voice_agent.home import project_home, novex_home


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "app.py").write_text("version=1\n")
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"workspace_folder": "project", "chat_file_browsing": True,
                               "chat_file_editing": True, "user_skills": False}))
    h = build_harness(tmp_path / "data", cfg)
    try:
        yield h, h.start("local", "UTC", "start")["id"], folder
    finally:
        h.store.close()


def run(h, sid, text):
    h.submit("local", sid, text, h.get("local", sid)["revision"], uuid4().hex)
    assert h.dispatch_one()
    if h.get("local", sid)["status"] == "approved":
        assert h.dispatch_one()
    return h.get("local", sid)


def draft(**extra):
    args = {"page": "notes/tracing.md", "text": "# Opik\n## Spans\nCheck traces.\n## More\n[[related]]",
            "sources": ["app.py"], **extra}
    return "/tool wiki__propose " + json.dumps(args)


def approve(h, sid, proposed):
    h.decide("local", sid, "approve", proposed["revision"], uuid4().hex)
    assert h.dispatch_one()
    return json.loads(h.get("local", sid)["message"])


def test_supervised_wiki_lifecycle(project):
    h, sid, folder = project
    h.manage("local", sid, "mode", "auto", 0, "mode")
    pending = run(h, sid, draft())
    assert pending["status"] == "awaiting_approval" and "upgrade" not in pending["pending"]
    assert not (folder / ".novex").exists()
    with pytest.raises(Conflict):
        h.decide("local", sid, "approve", pending["revision"] - 1, "stale")
    assert approve(h, sid, pending)["saved"]
    path = project_home(folder) / "wiki/notes/tracing.md"
    assert not (folder / ".novex").exists()
    assert sha256((folder / "app.py").read_bytes()).hexdigest() in path.read_text()
    assert json.loads(run(h, sid, "/wiki search opik")["message"])["pages"] == ["notes/tracing.md"]
    result = json.loads(run(h, sid, "/wiki read notes/tracing.md#Spans")["message"])
    assert not result["stale"] and "Check traces" in result["text"] and "More" not in result["text"]
    assert json.loads(run(h, sid, "/wiki links notes/tracing.md")["message"])["links"] == ["related.md"]
    assert json.loads(run(h, sid, "/wiki lint")["message"])["issue_count"] == 1
    (path.parents[1] / "related.md").write_text("# Related")
    assert json.loads(run(h, sid, "/wiki rebuild")["message"])["total"] == 2
    assert json.loads(run(h, sid, "/wiki links related.md")["message"])["backlinks"] == ["notes/tracing.md"]
    pending = run(h, sid, draft(version=result["version"], text="Replacement"))
    path.write_text("# User changed this page")
    assert approve(h, sid, pending)["saved"] is False
    assert "User changed" in path.read_text()
    assert json.loads(run(h, sid, "/wiki search opik")["message"])["total"] == 0


def test_changed_evidence_and_declined_drafts_never_write(project):
    h, sid, folder = project
    pending = run(h, sid, draft())
    h.decide("local", sid, "skip", pending["revision"], "no")
    assert not (folder / ".novex").exists()
    pending = run(h, sid, draft())
    (folder / "app.py").write_text("version=2")
    assert not approve(h, sid, pending)["saved"]
    assert not (folder / ".novex").exists()
    assert approve(h, sid, run(h, sid, draft()))["saved"]
    (folder / "app.py").write_text("version=3")
    assert json.loads(run(h, sid, "/wiki read notes/tracing.md")["message"])["stale"]


def test_global_promotion_is_explicit_scoped_and_source_checked(project, tmp_path):
    h, sid, folder = project
    h.manage("local", sid, "mode", "auto", 0, "mode")
    first = tmp_path / "another" / folder.name
    first.mkdir(parents=True)
    assert project_home(first) != project_home(folder)
    assert approve(h, sid, run(h, sid, draft(text="# Durable\nCheck traces.")))["saved"]
    target = novex_home() / "wiki/notes/tracing.md"
    command = "/wiki promote notes/tracing.md"
    pending = run(h, sid, command)
    assert pending["status"] == "awaiting_approval" and not target.exists()
    assert pending["pending"]["arguments"]["text"] == "# Durable\nCheck traces."
    h.decide("local", sid, "skip", pending["revision"], "no-promote")
    assert not target.exists()
    pending = run(h, sid, command)
    (folder / "app.py").write_text("version=2")
    assert not approve(h, sid, pending)["saved"] and not target.exists()
    (folder / "app.py").write_text("version=1\n")
    assert approve(h, sid, run(h, sid, command))["saved"]
    assert "app.py" not in target.read_text()
    assert run(h, sid, command)["status"] == "failed"
    assert approve(h, sid, run(h, sid, draft(page="private.md", text="Only this project")))["saved"]
    h.share_repository("local", sid, str(first), h.get("local", sid)["revision"], "switch")
    assert json.loads(run(h, sid, "/wiki")["message"])["pages"] == ["@global/notes/tracing.md"]
    result = json.loads(run(h, sid, "/wiki read notes/tracing.md")["message"])
    assert result["scope"] == "global" and "Check traces" in result["text"]
    assert "error" in json.loads(run(h, sid, "/wiki read private.md")["message"])
    assert not (first / ".novex").exists() and not (folder / ".novex").exists()


def test_team_overrides_require_explicit_destination(project):
    h, sid, folder = project
    assert approve(h, sid, run(h, sid, draft(page="same.md", text="Private")))["saved"]
    assert approve(h, sid, run(h, sid, draft(page="@team/same.md", text="Team")))["saved"]
    assert (folder / ".novex/wiki/same.md").is_file()
    assert json.loads(run(h, sid, "/wiki read same.md")["message"])["scope"] == "team"
    assert "Private" in json.loads(run(h, sid, "/wiki read @private/same.md")["message"])["text"]
    assert set(json.loads(run(h, sid, "/wiki")["message"])["pages"]) == {"@team/same.md", "@private/same.md"}
    assert run(h, sid, draft(page="@global/other.md"))["status"] == "failed"
    assert run(h, sid, draft(page="@private/../../outside.md"))["status"] == "failed"
    with pytest.raises(ValueError, match="private"):
        h.share_repository("local", sid, str(novex_home()), h.get("local", sid)["revision"], "private-home")


def test_approved_update_and_checkpoint_restore(project):
    h, sid, folder = project
    version = approve(h, sid, run(h, sid, draft()))["version"]
    assert approve(h, sid, run(h, sid, draft(version=version, text="# Updated")))["saved"]
    path = project_home(folder) / "wiki/notes/tracing.md"
    assert "# Updated" in path.read_text()
    h.rewind("local", sid, 2, h.get("local", sid)["revision"], "restore")
    assert "# Opik" in path.read_text()


def test_learning_goes_through_model_and_review(project):
    h, sid, folder = project
    h.model = Mock()
    args = json.loads(draft().split(" ", 2)[2])
    h.model.respond.return_value = {"tool_calls": [{"function": {"name": "wiki__propose",
                                                                  "arguments": json.dumps(args)}}]}
    pending = run(h, sid, "/wiki learn")
    assert pending["status"] == "awaiting_approval"
    assert "verified work" in h.model.respond.call_args.args[0][-1]["content"]
    assert not (folder / ".novex").exists()
    assert approve(h, sid, pending)["saved"]


def test_wiki_skips_linked_pages_and_hidden_sources(project, tmp_path):
    h, sid, folder = project
    outside = tmp_path / "private.md"
    outside.write_text("do not index me")
    root = folder / ".novex/wiki"
    root.mkdir(parents=True)
    (root / "linked.md").hardlink_to(outside)
    (root / "keys.md").write_text("password=hidden")
    assert json.loads(run(h, sid, "/wiki")["message"])["total"] == 0
    assert "error" in json.loads(run(h, sid, "/wiki read linked.md")["message"])
    assert "error" in json.loads(run(h, sid, "/wiki read keys.md")["message"])
    assert outside.read_text() == "do not index me"


def test_wiki_rejects_invalid_paths_secrets_and_automatic_generic_edits(project):
    h, sid, folder = project
    for args in ({"page": "../outside.md"}, {"page": "c:/absolute.md"}, {"page": "notes/CON.md"},
                 {"sources": ["../outside.md"]}, {"sources": [".env"]}, {"text": "token=unsafe-value"}):
        assert run(h, sid, draft(**args))["status"] == "failed"
    assert not (folder / ".novex").exists()
    for path in (".novex/wiki/test.md", ".\\.NOVEX\\wiki\\x.md"):
        assert not standing_approval({"approval_mode": "auto"}, {"tool": "repo__write", "policy": "confirm",
                                     "boundary": "checkout", "arguments": {"path": path}})


def test_compact_and_switch_project_preserve_journal_and_isolate_knowledge(project, tmp_path):
    h, sid, folder = project
    root = folder / ".novex/wiki"
    root.mkdir(parents=True)
    (root / "special.md").write_text("# Opik\nprivate_detail " * 220)
    assert run(h, sid, "/wiki read special.md")["knowledge_refs"][0]["page"] == "special.md"
    h.model = Mock()
    h.model.respond.return_value = {"content": "Continue."}
    h.compact("local", sid, h.get("local", sid)["revision"], "compact")
    state = run(h, sid, "Explain Opik")
    prompt = json.dumps(h.model.respond.call_args.args[0])
    assert "special.md" in prompt and "Reload if relevant" in prompt
    assert state["retrieval"]["wiki_candidates"] == 1
    other = tmp_path / "other"
    other.mkdir()
    h.share_repository("local", sid, str(other), state["revision"], "switch")
    state = run(h, sid, "Explain Opik")
    assert "special.md" not in json.dumps(h.model.respond.call_args.args[0])
    assert "private_detail" in json.dumps(state["history"])
    assert state["retrieval"]["wiki_candidates"] == 0
    assert not any(t["name"].startswith("wiki__") for t in h.tools("alice", h.start("alice", "UTC", "a")["id"]))


def test_skill_section_paging_and_shortlist(tmp_path):
    for index in range(30):
        path = tmp_path / f"topic-{index}"
        path.mkdir()
        (path / "SKILL.md").write_text(f"---\ndescription: topic-{index} instructions\n---\n" +
                                       '# Intro\n## Steps\n' + '"\\' * 7000 + '\n# End\nEnd.')
    manager = SkillManager(tmp_path)
    report = {}
    prompt = manager.instructions("topic-29", report)
    assert report["selected_skills"][0] == "topic-29" and len(report["selected_skills"]) <= 4
    assert "topic-17" not in prompt
    load = manager.tools()["skill__load"][1]
    chunks, offset = [], 0
    while offset is not None:
        result = load("topic-29", section="Steps", offset=offset)
        assert len(json.dumps(result)) < 12000
        chunks.append(result["instructions"])
        offset = result["next_offset"]
    assert "".join(chunks) == '## Steps' + os.linesep + '"\\' * 7000
    assert page("## A\n~~~\n# B\n~~~\n# C", "text", "A")["text"].endswith("~~~")


def test_dynamic_tool_search_expands_next_step_without_bypassing_approval(project):
    h, sid, folder = project
    external = {f"example__tool_{i}": Tool(f"example__tool_{i}", "demo", {"type": "object"}, "confirm", str(i))
                for i in range(60)}
    h.registry = Mock(spec=["discover", "invoke"])
    h.registry.discover.return_value = external
    h.model = Mock()
    def call(name, args):
        return {"tool_calls": [{"function": {"name": name, "arguments": json.dumps(args)}}]}
    h.model.respond.side_effect = [call(SEARCH.name, {"query": "example__tool_59"}), call("example__tool_59", {})]
    assert "example__tool_59" not in shortlist(external, "hello")
    assert run(h, sid, "hello")["status"] == "queued"
    assert h.dispatch_one()
    state = h.get("local", sid)
    assert state["status"] == "awaiting_approval" and state["pending"]["tool"] == "example__tool_59"
    assert state["retrieval"]["tools_sent"] == 24
    assert state["retrieval"]["schema_characters"] > 0
    h.registry.invoke.assert_not_called()
