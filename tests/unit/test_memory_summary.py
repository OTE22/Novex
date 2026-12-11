"""Summary compaction, the per-session memory file and project instruction files."""
import os

import pytest

from voice_agent.application.harness.compaction import (compact_history, context_messages, summary_request,
                                                        transcript)
from voice_agent.application.session_memory import render_session_memory
from voice_agent.infrastructure.chat_files import INSTRUCTION_CHARACTERS, project_instructions


def session(exchanges, size=3000):
    history = []
    for index in range(exchanges):
        history += [{"role": "user", "content": f"request {index} " + "x" * size},
                    {"role": "assistant", "content": f"answer {index}"}]
    return {"id": "s-1", "timezone": "UTC", "status": "done", "history": history}


def test_a_summary_replaces_excerpts_in_the_prompt():
    state = session(6)
    assert compact_history(state, summary="## Goal\nShip the parser.")
    checkpoint = state["compaction"]
    assert checkpoint["summary_through"] == checkpoint["through"] == 12 and checkpoint["count"] == 1
    text = str(context_messages(state))
    assert "Ship the parser." in text and "Earlier conversation excerpts" not in text


def test_without_a_new_summary_the_previous_one_stays_and_excerpts_cover_the_rest():
    state = session(4)
    compact_history(state, summary="## Goal\nFirst part.")
    state["history"] += session(3)["history"]
    assert compact_history(state, summary=None)
    checkpoint = state["compaction"]
    assert checkpoint["summary"] == "## Goal\nFirst part." and checkpoint["summary_through"] == 8
    assert checkpoint["through"] == 14 and checkpoint["count"] == 2
    text = str(context_messages(state))
    assert "First part." in text and "Earlier conversation excerpts" in text


def test_summaries_are_bounded_and_blank_ones_are_ignored():
    state = session(6)
    compact_history(state, summary="   ")
    assert "summary" not in state["compaction"]
    state = session(6)
    compact_history(state, summary="y" * 10000)
    assert len(state["compaction"]["summary"]) == 4000


def test_the_summary_request_bounds_tool_output_and_keeps_both_ends():
    history = [{"role": "user", "content": "first request"},
               {"role": "assistant", "content": None, "tool_calls": [{"function": {"name": "repo__read", "arguments": "{}"}}]},
               {"role": "tool", "content": "z" * 5000}]
    text = transcript(history)
    assert "TOOL CALL repo__read" in text and "TOOL RESULT: " + "z" * 600 in text and "z" * 601 not in text
    long = transcript([{"role": "user", "content": f"line {i} " + "q" * 3000} for i in range(40)], limit=9000)
    assert len(long) < 9100 and long.startswith("USER: line 0") and "line 39" in long and "omitted" in long
    state = {**session(2), "compaction": {"through": 2, "summary": "Earlier summary."}, "goal": {"text": "Fix bugs"}}
    request = summary_request(state, (2, 4))
    assert "Earlier summary." in request[1]["content"] and "Fix bugs" in request[1]["content"]
    assert "request 1" in request[1]["content"] and "request 0" not in request[1]["content"]


def test_session_memory_markdown():
    state = {**session(1), "name": "Parser work", "shared_path": {"path": "E:/code"},
             "compaction": {"through": 2, "count": 1, "summary": "## Goal\nShip it."}}
    text = render_session_memory(state)
    assert text.startswith("# Session Parser work") and "Shared folder: E:/code" in text and "## Goal\nShip it." in text
    fallback = render_session_memory({**state, "compaction": {"excerpts": [{"request": "hi", "assistant": "hello"}]}})
    assert "No model summary yet" in fallback and "**Request:** hi" in fallback


def test_project_instructions_are_read_from_the_folder_root_only(tmp_path):
    (tmp_path / "AGENTS.md").write_text("\ufeffUse uv.\n", encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("Run the tests.", encoding="utf-8")
    (tmp_path / "NOVEX.md").mkdir()
    folder = {"path": str(tmp_path), "kind": "folder"}
    assert project_instructions(folder) == [("AGENTS.md", "Use uv."), ("CLAUDE.md", "Run the tests.")]
    assert project_instructions({"path": str(tmp_path / "AGENTS.md"), "kind": "file"}) == []
    assert project_instructions(None) == []
    (tmp_path / "AGENTS.md").write_text("a" * (INSTRUCTION_CHARACTERS + 50), encoding="utf-8")
    assert sum(len(text) for _, text in project_instructions(folder)) == INSTRUCTION_CHARACTERS


def test_project_instructions_skip_links_out_of_the_folder(tmp_path):
    outside = tmp_path / "secret.md"
    outside.write_text("outside", encoding="utf-8")
    folder = tmp_path / "project"
    folder.mkdir()
    try:
        os.symlink(outside, folder / "AGENTS.md")
    except (OSError, NotImplementedError):
        pytest.skip("Creating symbolic links needs extra rights on this system.")
    assert project_instructions({"path": str(folder), "kind": "folder"}) == []


def test_a_summary_longer_than_the_history_falls_back_to_excerpts():
    state = session(3, size=400)
    assert compact_history(state, summary="s" * 3900)
    assert "summary" not in state["compaction"] and state["compaction"]["through"] == 6
