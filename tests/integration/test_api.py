import json
from time import monotonic, sleep

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app


def test_model_selects_real_external_tool_and_answers(tmp_path, provider):
    endpoint, calls = provider
    model = FastAPI()
    prompts = []

    @model.post("/chat/completions")
    def complete(body: dict):
        prompts.append(body)
        if body["messages"][-1]["role"] == "tool":
            result = json.loads(body["messages"][-1]["content"])
            if isinstance(result, list):
                result = json.loads(result[0])
            message = {"content": result["events"][0]["title"]}
        else:
            message = {"tool_calls": [{"function": {"name": "work__list_events", "arguments": '{"day": "tomorrow"}'}}]}
        return {"choices": [{"message": message}]}

    with serve(model) as llm:
        config = tmp_path / "agent.json"
        config.write_text(json.dumps({"servers": {"work": {"url": endpoint, "tools": {"list_events": "read"}}},
                                      "model": {"url": llm + "/chat/completions", "model": "fixture"}}))
        harness = build_harness(tmp_path, config)
        with TestClient(create_app(harness, {"alice": "a" * 32, "bob": "b" * 32})) as client:
            assert client.get("/sessions").status_code == 401
            client.headers["Authorization"] = "Bearer " + "a" * 32
            assert [t["name"] for t in client.get("/tools").json()] == ["work__list_events"]
            start = {"command_id": "start", "timezone": "Asia/Beirut"}
            session = client.post("/sessions", json=start).json()
            assert session == client.post("/sessions", json=start).json()
            path = "/sessions/" + session["id"]
            body = {"text": "Check my external calendar for tomorrow.", "revision": 0, "command_id": "q"}
            assert client.post(path + "/turns", json=body).json()["status"] == "queued"
            deadline = monotonic() + 10
            while client.get(path).json()["status"] != "done" and monotonic() < deadline:
                sleep(0.05)
            assert client.get(path).json()["message"] == "Design review"
            assert [p["tools"][0]["function"]["name"] for p in prompts] == ["work__list_events"] * 2
            assert [e["kind"] for e in client.get(path + "/events?after=2").json()] == [
                "tool_requested", "tool_started", "tool_completed", "answered"]
            client.headers["Authorization"] = "Bearer " + "b" * 32
            assert client.get(path).status_code == client.get(path + "/events").status_code == 404
        from pathlib import Path
        from voice_agent.evaluation import run_cases
        evaluation = build_harness(tmp_path / "evaluations", config)
        try:
            for suite in ("tool_accuracy", "conversation_quality"):
                cases = json.loads((Path("evals") / suite / "lookup.json").read_bytes())
                assert all(row["passed"] for row in run_cases(cases, evaluation))
        finally:
            evaluation.store.close()
    assert calls == [("read", "tomorrow")] * 3

