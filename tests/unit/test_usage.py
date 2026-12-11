"""Token accounting, pricing, budgets, live progress and stream parsing for thinking and usage."""
import json

import httpx
import pytest

from voice_agent.application.harness.compaction import context_gauge, effective_budget
from voice_agent.application.harness.live_progress import THINKING_TAIL, LiveProgress
from voice_agent.application.usage import budget_stop, normalize_usage, price, record_call
from voice_agent.config import ModelConfig
from voice_agent.infrastructure.llm.accounts import openrouter_account, provider_accounts
from voice_agent.infrastructure.llm.catalog import ProviderCatalog, context_window
from voice_agent.infrastructure.llm.chat import ChatModel, FallbackModel


def test_usage_shapes_from_different_providers():
    openrouter = normalize_usage({"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200, "cost": 0.0042,
                                  "completion_tokens_details": {"reasoning_tokens": 150},
                                  "prompt_tokens_details": {"cached_tokens": 600}})
    assert openrouter == {"input": 1000, "output": 200, "reasoning": 150, "cached": 600, "reported": True,
                          "total": 1200, "cost": 0.0042}
    responses = normalize_usage({"input_tokens": 10, "output_tokens": 5})
    assert (responses["input"], responses["output"], responses["total"]) == (10, 5, 15)
    assert normalize_usage({"total_tokens": 17})["total"] == 17
    assert normalize_usage(None) == {"input": 0, "output": 0, "reasoning": 0, "cached": 0, "reported": False, "total": 0}
    hostile = normalize_usage({"prompt_tokens": -5, "completion_tokens": True, "cost": "1"})
    assert hostile["input"] == hostile["output"] == 0 and "cost" not in hostile


def test_prices_prefer_provider_then_free_then_catalog():
    usage = normalize_usage({"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000})
    assert price({**usage, "cost": 0.5}, "openrouter/x", None) == (0.5, "provider")
    assert price(usage, "openrouter/nvidia/model:free", None) == (0.0, "free")
    assert price(usage, "opencode/deepseek-v4.1-flash-free", None) == (0.0, "free")
    assert price(usage, "openrouter/x", {"free": True}) == (0.0, "free")
    assert price(usage, "openrouter/x", {"usd_per_token": {"prompt": "0.000001", "completion": "0.000004"}}) == (5.0, "catalog")
    assert price(usage, "nvidia/x", None) == (None, "unknown")


def test_record_call_tracks_session_turn_and_legacy_totals():
    state = {"history": [{"role": "user", "content": "a"}], "usage": {"total_tokens": 5, "prompt_tokens": 5}}
    record_call(state, {"usage": {"prompt_tokens": 100, "completion_tokens": 20, "cost": 0.01}}, "p/m", None, 1500)
    record_call(state, {"usage": {"prompt_tokens": 150, "completion_tokens": 30}}, "p/m:free", {"context": 1000}, 500)
    assert state["usage"]["calls"] == 2 and state["usage"]["input"] == 250 and state["usage"]["total_tokens"] == 305
    assert state["usage"]["cost"] == pytest.approx(0.01)
    assert state["turn_usage"] == {"turn": 1, "calls": 2, "input": 250, "output": 50, "reasoning": 0, "cached": 0,
                                   "cost": pytest.approx(0.01), "ms": 2000}
    assert state["last_call"]["free"] and state["last_call"]["context_window"] == 1000
    state["history"].append({"role": "user", "content": "b"})
    record_call(state, {"usage": {"prompt_tokens": 1, "completion_tokens": 1}}, "nvidia/paid", None, 10)
    assert state["turn_usage"]["turn"] == 2 and state["turn_usage"]["calls"] == 1
    assert state["usage"]["unpriced_calls"] == 1 and "cost" not in state["turn_usage"]


def test_budget_stops_before_the_limit_and_raises_scale_it():
    state = {"history": [{"role": "user", "content": "a"}], "usage": {"cost": 0.5, "input": 900, "output": 100},
             "turn_usage": {"turn": 1, "input": 900, "output": 100}}
    assert budget_stop(state, {}) is None
    assert "session budget" in budget_stop(state, {"session_usd": 0.5})
    assert budget_stop(state, {"session_usd": 0.6}) is None
    assert "one request" in budget_stop(state, {"turn_tokens": 1000})
    state["budget_raises"] = 1
    assert budget_stop(state, {"turn_tokens": 1000, "session_usd": 0.5}) is None
    # A new request starts a fresh turn budget.
    state["history"].append({"role": "user", "content": "b"})
    state.pop("budget_raises")
    assert budget_stop(state, {"turn_tokens": 1000}) is None


def test_live_progress_is_bounded_ordered_and_can_hide_thinking():
    clock = iter(range(0, 1000)).__next__
    live = LiveProgress(clock=lambda: clock() / 10)
    assert live.get("o", "s") == {"version": 0, "active": False}
    live.feed("o", "s", {"thinking": "ignored before start"})
    live.start("o", "s", 0)
    live.feed("o", "s", {"model": "a/m"})
    live.feed("o", "s", {"thinking": "x" * (THINKING_TAIL + 50)})
    live.feed("o", "s", {"output": "Hello"})
    view = live.get("o", "s")
    assert view["active"] and view["phase"] == "responding" and len(view["thinking"]) == THINKING_TAIL
    assert view["thinking_chars"] == THINKING_TAIL + 50 and view["thinking_ms"] > 0
    assert view["estimated_output_tokens"] == (THINKING_TAIL + 55) // 4
    live.feed("o", "s", {"model": "b/m"})
    assert live.get("o", "s")["attempt"] == 1
    live.finish("o", "s")
    done = live.get("o", "s", include_thinking=False)
    assert not done["active"] and done["thinking"] == "" and done["phase"] == "done"
    assert all(not key.startswith("_") for key in done)
    version = done["version"]
    live.feed("o", "s", {"thinking": "late"})
    assert live.get("o", "s")["version"] == version


def stream_lines(*chunks, usage=None):
    lines = [f"data: {json.dumps({'choices': [{'delta': delta, 'finish_reason': finish}]})}" for delta, finish in chunks]
    if usage:
        lines.append("data: " + json.dumps({"choices": [], "usage": usage}))
    return lines + ["data: [DONE]"]


def test_stream_reports_thinking_answer_tool_progress_and_final_usage():
    events = []
    lines = stream_lines(({"reasoning": "Let me check. "}, None),
                         ({"reasoning_content": "Then answer."}, None),
                         ({"reasoning_details": [{"type": "reasoning.text", "text": " More.", "index": 0}]}, None),
                         ({"content": "Done."}, "stop"),
                         usage={"prompt_tokens": 10, "completion_tokens": 4, "cost": 0.001})
    message = ChatModel._stream(lines, lambda text: None, events.append)
    assert [e.get("thinking") for e in events[:3]] == ["Let me check. ", "Then answer.", " More."]
    assert events[3] == {"output": "Done."} and message["usage"]["cost"] == 0.001
    broken = []
    def failing(event):
        broken.append(event)
        raise RuntimeError("display failed")
    # A failing progress consumer never breaks the model call.
    assert ChatModel._stream(lines, lambda text: None, failing)["content"] == "Done."
    tool = stream_lines(({"tool_calls": [{"index": 0, "id": "c", "function": {"name": "f", "arguments": '{"a":'}}]}, None),
                        ({"tool_calls": [{"index": 0, "function": {"arguments": "1}"}}]}, "tool_calls"))
    seen = []
    assert ChatModel._stream(tool, lambda text: None, seen.append)["tool_calls"][0]["function"]["arguments"] == '{"a":1}'
    assert seen == [{"tool": '{"a":'}, {"tool": "1}"}]


def test_requests_ask_for_stream_usage_unless_disabled(monkeypatch):
    sent = []

    class Response:
        headers = {"content-type": "text/event-stream"}
        def raise_for_status(self):
            pass
        def iter_lines(self):
            return iter(stream_lines(({"content": "ok"}, "stop")))
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def stream(method, url, json=None, **kwargs):
        sent.append(json)
        return Response()
    monkeypatch.setattr(httpx, "stream", stream)
    model = ChatModel(ModelConfig(url="http://127.0.0.1:9/v1/chat/completions", model="m"), "local/m", headers=lambda: {})
    events = []
    assert model.respond([{"role": "user", "content": "hi"}], {}, None, events.append)["content"] == "ok"
    assert sent[-1]["stream"] and sent[-1]["stream_options"] == {"include_usage": True}
    quiet = ChatModel(ModelConfig(url="http://127.0.0.1:9/v1/chat/completions", model="m", stream_usage=False),
                      "local/m", headers=lambda: {})
    quiet.respond([{"role": "user", "content": "hi"}], {}, None, events.append)
    assert "stream_options" not in sent[-1]


def test_fallback_names_each_attempt_and_the_model_that_answered():
    class Failing:
        selector = "a/m"
        def respond(self, messages, tools, on_text=None, on_progress=None):
            request = httpx.Request("POST", "https://example.org")
            raise httpx.HTTPStatusError("x", request=request, response=httpx.Response(503, request=request))

    class Answering:
        selector = "b/m"
        def respond(self, messages, tools, on_text=None, on_progress=None):
            on_progress({"output": "hi"})
            return {"content": "hi"}
    events = []
    reply = FallbackModel([Failing(), Answering()]).respond([], {}, None, events.append)
    assert reply == {"content": "hi", "served_by": "b/m"}
    assert events == [{"model": "a/m"}, {"model": "b/m"}, {"output": "hi"}]


def test_context_gauge_uses_the_fuller_measure_and_window_caps_the_budget():
    assert effective_budget(240000, None) == 240000
    assert effective_budget(240000, 32000) == 76800
    assert effective_budget(240000, 1000) == 8000
    state = {"context_characters": 50000, "last_call": {"input": 30000, "reported": True}}
    gauge = context_gauge(state, 100000, 32000)
    assert gauge["source"] == "tokens" and gauge["used"] == pytest.approx(0.9375)
    assert context_gauge(state, 100000)["used"] == 0.5
    assert context_gauge({}, 100000)["used"] == 0


def test_catalog_facts_are_parsed_and_never_block(monkeypatch):
    assert context_window({"context_length": 131072}) == 131072
    assert context_window({"limit": {"context": 200000}}) == 200000
    assert context_window({"top_provider": {"context_length": 8192}}) == 8192
    assert context_window({"context_length": True}) is None
    catalog = ProviderCatalog({})
    fetched = []
    monkeypatch.setattr(catalog, "models", lambda name, search="": fetched.append(name) or [])
    assert catalog.model_info("openrouter/x") is None
    catalog.cache["openrouter"] = (10**12, [{"id": "x", "context": 4096, "free": True}])
    assert catalog.model_info("openrouter/x") == {"id": "x", "context": 4096, "free": True}
    assert catalog.model_info("unknown/x") is None and catalog.model_info("openrouter") is None


def test_openrouter_account_reports_credit_without_the_key():
    class Reply:
        def raise_for_status(self):
            pass
        def json(self):
            return {"data": {"label": "sk-or-v1-abc...", "usage": 1.25, "limit": 10, "limit_remaining": 8.75,
                             "is_free_tier": False}}
    seen = {}
    row = openrouter_account({"Authorization": "Bearer secret"}, lambda url, **kw: seen.update(kw) or Reply())
    assert row == {"provider": "openrouter", "free_tier": False, "usage_usd": 1.25, "limit_usd": 10.0, "remaining_usd": 8.75}
    assert "secret" not in json.dumps(row) and seen["headers"]["Authorization"] == "Bearer secret"

    class Model:
        providers = [type("M", (), {"selector": "nvidia/x"})()]
    assert provider_accounts(Model()) == {"accounts": []}
