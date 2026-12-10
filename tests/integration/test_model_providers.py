"""Exercise catalog discovery, real HTTP inference and private provider tool continuations."""
import json
import os
import subprocess
import sys

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
import pytest

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.config import AgentConfig
from voice_agent.infrastructure.llm.catalog import LOCAL_SERVERS, ProviderCatalog
from voice_agent.presentation.api import create_app


@pytest.mark.parametrize("streaming", [False, True])
def test_catalog_selection_tool_roundtrip_and_isolation(tmp_path, provider, monkeypatch, streaming):
    endpoint, calls = provider
    upstream = FastAPI()
    model_requests = []
    list_requests = []
    monkeypatch.setenv("FIXTURE_PROVIDER_KEY", "mock-credential")
    monkeypatch.setenv("SECOND_FIXTURE_KEY", "mock-credential")
    headers = {"Authorization": "Bearer " + "a"*32}

    @upstream.get("/v1/models")
    def listing(req: Request):
        list_requests.append(req.headers["authorization"])
        if "after" not in req.query_params:
            return {"data":[{"id":"first"}], "has_more":True, "last_id":"first"}
        assert req.query_params["after"] == "first"
        return {"data": [{"id":"team/chat", "supported_parameters":["tools"],
                          "pricing":{"prompt":"0.001", "completion":"0.002"}},
                         {"id":"image", "architecture":{"output_modalities":["image"]}}]}

    @upstream.post("/v1/chat/completions")
    def complete(req: Request, body: dict):
        assert req.headers["authorization"] == "Bearer mock-credential"
        assert body["model"] == "team/chat" and body.get("stream", False) is streaming
        model_requests.append(body)
        if body["messages"][-1]["role"] == "user" and len(model_requests) == 1:
            call = {"id":"upstream-7", "type":"function", "function":{"name":"work__list_events","arguments":'{"day":"Monday"}'},
                    "extra_content":{"google":{"thought_signature":"private signature"}}}
            message = {"tool_calls":[call], "reasoning_content":"private fixture",
                       "reasoning_details":[{"index":0, "type":"reasoning.encrypted", "data":"token"}]}
        else:
            message = {"content": "Finished"}
        if body.get("stream"):
            first = dict(message)
            if "reasoning_details" in first:
                first["reasoning_details"] = [{"index":0, "type":"reasoning.encrypted", "data":"to"}]
                last = {"reasoning_details":[{"index":0,"data":"ken"}]}
            else:
                last = {}
            chunks = ["data: " + json.dumps({"choices":[{"delta":chunk}]}) + "\n\n" for chunk in (first,last)]
            return StreamingResponse(iter([*chunks, "data: [DONE]\n\n"]), media_type="text/event-stream")
        return {"choices":[{"message":message}]}

    with serve(upstream) as host:
        conf = {"base_url":host+"/v1", "token_env":"FIXTURE_PROVIDER_KEY", "streaming":streaming}
        config = tmp_path / "config.json"
        config.write_text(json.dumps({"providers":{"openrouter":conf, "second":dict(conf, models=["team/chat"], token_env="SECOND_FIXTURE_KEY")},
                                      "servers":{"work":{"url":endpoint, "tools":{"list_events":"read"}}}}))
        harness = build_harness(tmp_path, config)
        with TestClient(create_app(harness, {"local":"a"*32}, worker=False), headers=headers) as client:
            routes = client.get("/models").json()
            assert {"openrouter","nvidia","deepseek","moonshot","zai","minimax","qwen"} <= {p["id"] for p in routes}
            assert not list_requests and not model_requests
            row, = client.get("/models/openrouter?search=CHAT").json()
            assert row["id"] == "openrouter/team/chat" and row["tools"] and row["usd_per_token"]["prompt"] == "0.001"
            assert client.get("/models/openrouter?search=missing").json() == []
            assert list_requests == ["Bearer mock-credential"] * 2
            def select(name):
                return client.post("/configuration/model", json={"model":name})
            assert select("second/invalid").status_code == 422
            assert select("openrouter/team/chat").json()["model"] == "openrouter/team/chat"
            assert not model_requests
            sid = harness.start("local","UTC","start")["id"]
            harness.turn("local",sid,"Check my calendar",0,"turn")
            assert harness.dispatch_one() and harness.dispatch_one() and harness.dispatch_one()
            assert harness.get("local",sid)["message"] == "Finished" and len(calls) == 1
            assistant, tool = model_requests[1]["messages"][-2:]
            assert assistant["reasoning_content"] == "private fixture" and assistant["reasoning_details"][0]["data"] == "token"
            assert assistant["tool_calls"][0]["id"] == tool["tool_call_id"] == "upstream-7"
            assert assistant["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "private signature"
            assert "private fixture" not in client.get("/sessions/"+sid+"/events").text
            local_id = harness.get("local",sid)["history"][1]["tool_calls"][0]["id"]
            assert harness.store.model_continuations("other",sid,[local_id]) == {}
            # A different route with distinct credentials must never receive the private continuation.
            assert select("second/team/chat").json()["fallbacks"] == []
            harness.turn("local",sid,"Summarize",harness.get("local",sid)["revision"],"again")
            assert harness.dispatch_one() and "private fixture" not in json.dumps(model_requests[-1])
            assert "upstream-7" not in json.dumps(model_requests[-1])
            assert "private signature" not in json.dumps(model_requests[-1])
            assert harness.store.model_continuations("local",sid,[local_id])
            harness.manage("local",sid,"delete","",harness.get("local",sid)["revision"],"delete")
            with harness.store._connection() as db:
                assert db.execute("SELECT 1 FROM model_continuations WHERE session=?", (sid,)).fetchone() is None


def test_provider_cli_and_pins(tmp_path, monkeypatch):
    config = tmp_path/"agent.json"
    config.write_text(json.dumps({"model":"local/demo", "providers":{"local":{"base_url":"http://localhost:1/v1",
                                    "models":["demo","other"]}}}))
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    harness = build_harness(tmp_path, config)
    with serve(create_app(harness, {"local":"a"*32}, worker=False)) as url:
        env = {**os.environ, "VOICE_AGENT_URL":url, "VOICE_AGENT_TOKEN":"a"*32, "NO_PROXY":"127.0.0.1"}
        def cli(*args, stdin=None):
            return subprocess.run([sys.executable,"-m","voice_agent.cli",*args],text=True, input=stdin,
                                  capture_output=True, env=env, timeout=15)
        assert json.loads(cli("models","local","--search","other").stdout) == [{"id":"local/other"}]
        assert json.loads(cli("model","local/other").stdout)["model"] == "local/other"
        failed = cli("model","nvidia/team/model")
        assert failed.returncode and "NVIDIA_API_KEY" in failed.stderr
        assert json.loads(cli("model").stdout)["model"] == "local/other"
        out = cli("tui",stdin="/models local demo\n/model local/demo\n/quit\n")
        assert out.returncode == 0 and "local/demo" in out.stdout
    with pytest.raises(ValueError):
        AgentConfig.model_validate({"providers":{"bad/name":{"base_url":"https://example.test/v1"}}})
    with pytest.raises(ValueError):
        ProviderCatalog({}).resolve("unknown/model")


@pytest.mark.parametrize(("engine", "port", "model"), [
    ("ollama", 11434, "qwen2.5:1.5b"),
    ("vllm", 8000, "Qwen/Qwen2.5-7B-Instruct"),
    ("sglang", 30000, "local-chat"),
])
def test_local_engine_discovery_and_approved_tool(tmp_path, provider, monkeypatch, engine, port, model):
    selector = f"{engine}/{model}"
    route = ProviderCatalog({}).resolve(selector)
    assert route.url == f"http://127.0.0.1:{port}/v1/chat/completions"
    assert route.model == model and route.token_env is None
    upstream = FastAPI()
    requests = []
    loaded = []

    @upstream.get("/v1/models")
    def list_models(req: Request):
        assert "authorization" not in req.headers
        return {"object": "list", "data": [{"id": item, "object": "model"} for item in loaded]}

    @upstream.post("/v1/chat/completions")
    def chat(req: Request, body: dict):
        assert "authorization" not in req.headers and body["model"] == model
        assert body["tools"][0]["function"]["name"] == "work__add_note"
        if engine in {"vllm", "sglang"}:
            assert body["parallel_tool_calls"] is False
        else:
            assert "parallel_tool_calls" not in body
        requests.append(body)
        if body["messages"][-1]["role"] == "tool":
            assert body["messages"][-1]["tool_call_id"] == "local-1"
            delta = {"content": "Note saved."}
        else:
            delta = {"tool_calls": [{"index": 0, "id": "local-1", "type": "function",
                                     "function": {"name": "work__add_note", "arguments": '{"text":"hello"}'}}]}
        chunk = json.dumps({"choices": [{"delta": delta, "finish_reason": "tool_calls" if "tool_calls" in delta else "stop"}]})
        return StreamingResponse(iter([f"data: {chunk}\n\n", "data: [DONE]\n\n"]), media_type="text/event-stream")

    endpoint, effects = provider
    with serve(upstream) as url:
        settings = {"servers": {"work": {"url": endpoint, "tools": {"add_note": "confirm"}}}}
        if engine == "ollama":
            monkeypatch.setitem(LOCAL_SERVERS, engine, url + "/v1")
        else:
            settings["providers"] = {engine: {"base_url": url + "/v1", "timeout_seconds": 240}}
        config = tmp_path / "agent.json"
        config.write_text(json.dumps(settings))
        harness = build_harness(tmp_path, config)
        try:
            catalog = harness.model.catalog
            with monkeypatch.context() as env:
                env.setenv("HTTP_PROXY", "http://127.0.0.1:1")
                env.setenv("NO_PROXY", "")
                assert catalog.models(engine) == []
                loaded.append(model)
                assert [m["id"] for m in catalog.models(engine)] == [selector]
            harness.model.select(selector)
            assert not requests
            sid = harness.start("local", "UTC", "start")["id"]
            harness.turn("local", sid, "Save a note saying hello", 0, "turn")
            assert harness.dispatch_one()
            proposal = harness.get("local", sid)
            assert proposal["status"] == "awaiting_approval" and not effects
            harness.decide("local", sid, "approve", proposal["revision"], "ok")
            assert harness.dispatch_one() and harness.dispatch_one()
            assert harness.get("local", sid)["message"] == "Note saved."
            assert effects == [("write", "hello")] and len(requests) == 2
        finally:
            harness.store.close()
