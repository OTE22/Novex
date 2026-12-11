"""Live progress, usage recording, automatic compaction and budgets through the real harness and HTTP API."""
import json
from threading import Event, Thread
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from voice_agent.application.harness.compaction import SUMMARY_PROMPT
from voice_agent.bootstrap import build_harness
from voice_agent.domain import Conflict
from voice_agent.presentation.api import create_app


class Streaming:
    """A progress-aware model that thinks, reports usage and optionally blocks until released."""

    def __init__(self, replies=None, usage=None, gate=None):
        self.replies = list(replies or [])
        self.usage = usage or {"prompt_tokens": 1000, "completion_tokens": 50, "cost": 0.002}
        self.gate = gate
        self.calls = []

    def respond(self, messages, tools, on_text=None, on_progress=None):
        if messages[0]["content"] == SUMMARY_PROMPT:
            self.summaries = getattr(self, "summaries", 0) + 1
            return {"content": "## Goal\nAnswer the numbered questions.", "usage": {"prompt_tokens": 300, "completion_tokens": 20}}
        self.calls.append(messages)
        if on_progress:
            on_progress({"model": "test/model"})
            on_progress({"thinking": "Considering the request.\n"})
        if self.gate:
            self.gate.wait(5)
        reply = self.replies.pop(0) if self.replies else {"content": "Answer."}
        return {**reply, "usage": self.usage}


def harness_with(tmp_path, model, profile=None):
    config = tmp_path / "profile.json"
    config.write_text(json.dumps(profile or {}))
    h = build_harness(tmp_path / "data", config)
    h.model = model
    return h


def turn(h, sid, text):
    return h.turn("local", sid, text, h.get("local", sid)["revision"], uuid4().hex)


def test_each_call_records_usage_context_and_progress(tmp_path):
    h = harness_with(tmp_path, Streaming())
    sid = h.start("local", "UTC", "s")["id"]
    turn(h, sid, "hello")
    assert h.dispatch_one()
    state = h.get("local", sid)
    assert state["usage"]["calls"] == 1 and state["usage"]["input"] == 1000 and state["usage"]["cost"] == 0.002
    assert state["turn_usage"]["calls"] == 1 and state["last_call"]["cost_source"] == "provider"
    assert 0 < state["context"]["used"] < 1 and state["context"]["source"] == "characters"
    live = h.live.get("local", sid)
    assert not live["active"] and live["thinking"] == "Considering the request.\n" and live["model"] == "test/model"
    # Progress is never written to the session journal.
    assert all("thinking" not in json.dumps(e["state"]) or "Considering" not in json.dumps(e["state"])
               for e in h.events("local", sid, 0))


def test_auto_compaction_keeps_the_request_in_progress(tmp_path):
    model = Streaming()
    h = harness_with(tmp_path, model, {"context_characters": 8000})
    sid = h.start("local", "UTC", "s")["id"]
    for index in range(5):
        turn(h, sid, f"question {index} " + "x" * 1900)
        assert h.dispatch_one()
    state = h.get("local", sid)
    checkpoint = state["compaction"]
    assert checkpoint["auto"] is True and checkpoint["through"] > 0
    # The checkpoint stops exactly at the start of the request that was in progress when it ran,
    # and that request reached the model whole alongside the summary of what came before.
    current = state["history"][checkpoint["through"]]
    assert current["role"] == "user" and current["content"].startswith("question ")
    assert checkpoint["summary"] == "## Goal\nAnswer the numbered questions." and model.summaries >= 1
    compacted_call = next(m for m in model.calls if "Summary of the earlier conversation" in json.dumps(m))
    assert any(m.get("content") == current["content"] for m in compacted_call)
    assert state["context"]["used"] < 0.85


def test_budget_pauses_before_the_call_and_raise_continues(tmp_path):
    model = Streaming(usage={"prompt_tokens": 3000, "completion_tokens": 100, "cost": 0.5})
    h = harness_with(tmp_path, model, {"budget": {"session_usd": 0.5}})
    sid = h.start("local", "UTC", "s")["id"]
    turn(h, sid, "first")
    assert h.dispatch_one() and h.get("local", sid)["message"] == "Answer."
    turn(h, sid, "second")
    assert h.dispatch_one()
    state = h.get("local", sid)
    assert state["status"] == "done" and state["budget_paused"] and "Paused" in state["message"]
    assert len(model.calls) == 1
    kinds = [e["kind"] for e in h.events("local", sid, 0)]
    assert kinds[-1] == "budget_reached"
    key = uuid4().hex
    raised = h.manage("local", sid, "budget", "raise", state["revision"], key)
    assert raised["budget_raises"] == 1 and not raised.get("budget_paused")
    assert h.manage("local", sid, "budget", "raise", state["revision"], key)["revision"] == raised["revision"]
    with pytest.raises(ValueError):
        h.manage("local", sid, "budget", "more", raised["revision"], uuid4().hex)
    with pytest.raises(Conflict):
        h.manage("local", sid, "budget", "raise", state["revision"], uuid4().hex)
    turn(h, sid, "continue")
    assert h.dispatch_one() and h.get("local", sid)["message"] == "Answer." and len(model.calls) == 2


def test_progress_over_http_hides_thinking_from_viewers(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_AGENT_VIEWER_TOKEN", "v" * 32)
    gate = Event()
    h = harness_with(tmp_path, Streaming(gate=gate))
    sid = h.start("local", "UTC", "s")["id"]
    turn(h, sid, "think")
    worker = Thread(target=h.dispatch_one)
    with TestClient(create_app(h, {"local": "l" * 32}, worker=False)) as client:
        owner = {"Authorization": "Bearer " + "l" * 32}
        viewer = {"Authorization": "Bearer " + "v" * 32}
        worker.start()
        for _ in range(100):
            live = client.get(f"/sessions/{sid}/progress", headers=owner).json()
            if live.get("thinking_chars"):
                break
            gate.wait(0.02)
        assert live["active"] and live["phase"] == "thinking" and "Considering" in live["thinking"]
        hidden = client.get(f"/sessions/{sid}/progress", headers=viewer).json()
        assert hidden["thinking"] == "" and hidden["thinking_chars"] == live["thinking_chars"]
        assert client.get(f"/sessions/{sid}/progress", headers={"Authorization": "Bearer " + "x" * 32}).status_code == 401
        assert client.get("/sessions/missing/progress", headers=owner).status_code == 404
        gate.set()
        worker.join(5)
        profile = client.get("/configuration", headers=owner).json()
        assert "context_characters" in profile and "budget" in profile
        assert client.get("/configuration/account", headers=owner).status_code == 200


def test_live_stream_sends_progress_frames(tmp_path):
    from voice_agent.presentation.api.live import live_stream
    import asyncio
    h = harness_with(tmp_path, Streaming())
    sid = h.start("local", "UTC", "s")["id"]
    h.live.start("local", sid, 0)
    h.live.feed("local", sid, {"thinking": "secret plan"})

    class Request:
        calls = 0
        async def is_disconnected(self):
            Request.calls += 1
            return Request.calls > 3

    async def collect(include):
        Request.calls = 0
        response = live_stream(h, "local", sid, 10**9, Request(), include_thinking=include)
        return [chunk async for chunk in response.body_iterator]
    owner = "".join(asyncio.run(collect(True)))
    viewer = "".join(asyncio.run(collect(False)))
    assert "event: progress" in owner and "secret plan" in owner and '"kind": "progress"' in owner
    assert "event: progress" in viewer and "secret plan" not in viewer
