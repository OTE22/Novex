import json
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
import pytest

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.application.replay import journal
from voice_agent.domain import Conflict
from voice_agent.presentation.cli.activity import activity_lines


@pytest.mark.parametrize("streaming", [True, False])
def test_model_receives_both_results_with_original_ids(tmp_path, streaming):
    api = FastAPI()
    requests = []

    @api.post("/chat")
    def chat(body: dict):
        requests.append(body)
        if len(requests) == 2:
            return {"choices": [{"message": {"content": "Both sources inspected."}}]}
        calls = [{"index": i, "type": "function", "id": f"provider-{i}",
                  "extra_content": {"signature": f"private-{i}"},
                  "function": {"name": "repo__read", "arguments": json.dumps({"path": path})}}
                 for i, path in enumerate(("a.py", "b.py"))]
        if not streaming:
            return {"choices": [{"message": {"tool_calls": calls}}]}
        starts = [{**c, "function": {**c["function"], "arguments": "{"}} for c in calls]
        ends = [{"index": c["index"], "function": {"arguments": c["function"]["arguments"][1:]}} for c in reversed(calls)]
        frames = ["data: " + json.dumps({"choices": [{"delta": {"tool_calls": chunk}}]}) + "\n\n"
                  for chunk in (starts, ends)]
        return StreamingResponse(iter([*frames, "data: [DONE]\n\n"]), media_type="text/event-stream")

    root = tmp_path / "repo"
    root.mkdir()
    for name in ("a.py", "b.py"):
        (root / name).write_text("source " + name, encoding="utf-8")
    with serve(api) as url:
        profile = tmp_path / "profile.json"
        profile.write_text(json.dumps({"chat_file_browsing": True, "model": {
            "model": "fixture", "url": url + "/chat", "streaming": streaming}}))
        h = build_harness(tmp_path, profile)
        try:
            sid = h.start("local", "UTC", "s")["id"]
            h.share_repository("local", sid, str(root), 0, "grant")
            h.turn("local", sid, "Inspect both files", 1, "turn")
            for _ in range(5):
                assert h.dispatch_one()
            assert h.get("local", sid)["message"] == "Both sources inspected."
            assistant, first, second = requests[1]["messages"][-3:]
            assert [c["id"] for c in assistant["tool_calls"]] == [first["tool_call_id"], second["tool_call_id"]] == ["provider-0", "provider-1"]
            assert [c["extra_content"]["signature"] for c in assistant["tool_calls"]] == ["private-0", "private-1"]
            assert [json.loads(m["content"])["text"] for m in (first, second)] == ["source a.py", "source b.py"]
            events = list(journal(h, "local", sid))
            assert "private-0" not in json.dumps(events)
            lines = [line for e in events for line in activity_lines(e["kind"], e["state"])]
            assert sum("Running  repo__read" in line for line in lines) == 2
            assert any('Step 2 · Completed  repo__read "b.py"' in line for line in lines)
        finally:
            h.store.close()


@pytest.mark.parametrize("cancel_first", [True, False])
def test_each_effect_needs_approval_and_an_interruption_discards_the_rest(tmp_path, provider, cancel_first):
    url, writes = provider
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"servers":{"work":{"url":url, "tools":{"add_note":"confirm"}}}}))
    h = build_harness(tmp_path, profile)
    try:
        h.model = Mock()
        h.model.respond.side_effect = [{"tool_calls": [
            {"function":{"name":"work__add_note","arguments":json.dumps({"text":text})}}
            for text in ("one","two","three")]}, {"content":"New turn."}]
        sid = h.start("local", "UTC", "s")["id"]
        h.turn("local", sid, "Write notes", 0, "turn")
        assert h.dispatch_one()
        first = h.get("local", sid)
        assert first["status"] == "awaiting_approval" and writes == []
        h.decide("local", sid, "approve", first["revision"], "yes")
        assert h.dispatch_one() and h.dispatch_one()
        second = h.get("local", sid)
        assert second["status"] == "awaiting_approval" and second["pending"]["arguments"] == {"text":"two"}
        with pytest.raises(Conflict):
            h.decide("local", sid, "approve", first["revision"], "stale")
        if cancel_first:
            h.decide("local", sid, "cancel", second["revision"], "cancel")
        h.turn("local", sid, "Stop writing", second["revision"], "next")
        assert h.dispatch_one() and not h.dispatch_one()
        assert writes == [("write", "one")]
    finally:
        h.store.close()


@pytest.mark.parametrize("mode", ["long", "repeat", "limit", "limit_empty", "empty", "partial"])
def test_repository_turn_finishes_from_observed_results(tmp_path, mode):
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"chat_file_browsing": True, "max_tool_steps": 2 if mode.startswith("limit") else 64}))
    root = tmp_path / "repo"
    root.mkdir()
    for i in range(10):
        (root / f"{i}.txt").write_text(str(i))
    def read(i):
        return {"function": {"name": "repo__read", "arguments": json.dumps({"path": f"{i}.txt"})}}
    done = {"content": "Summary of the files."}
    replies = {
        "long": [{"tool_calls": [read(i) for i in range(9)]}, {"tool_calls": [read(9)]}, done],
        "repeat": [{"tool_calls": [read(0)]}] * 3 + [done],
        "limit": [{"tool_calls": [read(0), read(1)]}, {"tool_calls": [read(2)]}],
        "limit_empty": [{"tool_calls": [read(0), read(1)]}, {"content": ""}, done],
        "empty": [{"tool_calls": [read(0)]}, {"content": ""}, done],
        "partial": [{"tool_calls": [read(0)]}, {"content": ""}, {"content": ""}],
    }
    h = build_harness(tmp_path, profile)
    h.model = Mock()
    h.model.respond.side_effect = replies[mode]
    try:
        sid = h.start("local", "UTC", "s")["id"]
        h.share_repository("local", sid, str(root), 0, "grant")
        h.turn("local", sid, "Inspect files", 1, "turn")
        for _ in range(30):
            if not h.dispatch_one():
                break
        state = h.get("local", sid)
        assert state["status"] == "done"
        assert state["steps"] == {"long": 10, "repeat": 2, "limit": 2, "limit_empty": 2, "empty": 1, "partial": 1}[mode]
        if mode != "long":
            assert h.model.respond.call_args.args[1] == {}
        if mode in {"partial", "limit"}:
            assert "Partial result" in state["message"] and "repo__read" in state["message"]
        else:
            assert state["message"] == done["content"]
    finally:
        h.store.close()
