"""Exercise real terminal keys and the provider setup path using an isolated model endpoint."""
import asyncio
import json
import os

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from tests.conftest import serve
from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app
from voice_agent.presentation.cli import model_picker
from voice_agent.presentation.cli.editor import make_editor
from voice_agent.presentation.cli.terminal import COMMANDS


def test_slash_opens_live_help_and_selects_with_arrows(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_AGENT_CLIENT_DATA", str(tmp_path))
    monkeypatch.setenv("TERM", "xterm-256color")
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
        editor = make_editor({}, COMMANDS)
        seen = {}
        async def type_command():
            pipe.send_text("/")
            for _ in range(150):
                await asyncio.sleep(0.01)
                completions = editor.default_buffer.complete_state
                if completions:
                    seen.update({item.text: item.display_meta_text for item in completions.completions})
                    break
            pipe.send_text("model")
            await asyncio.sleep(0.1)
            pipe.send_text("\x1b[B\x1b[B\r")
        async def exercise():
            return await asyncio.wait_for(editor.prompt_async(
                pre_run=lambda: editor.app.create_background_task(type_command())), timeout=8)
        result = asyncio.run(exercise())
        assert seen["/models"] and seen["/help"] and seen["/stats"] and "/logout" not in seen
        assert result == "/models"


def test_model_window_filter_arrows_enter_and_cancel():
    rows = [(str(i), f"source/model-{i:03}") for i in range(40)]
    def interact(keys, function, *args):
        with create_pipe_input() as pipe, create_app_session(input=pipe, output=DummyOutput()):
            pipe.send_text(keys)
            return function(*args)
    assert interact("model-03\x1b[B\x1b[B\x1b[A\r", model_picker.choose, "Models", rows) == "31"
    assert interact("\x1b", model_picker.choose, "Models", rows) is None
    provider = {"id": "fixture", "base_url": "https://fixture.test/v1", "ready": False}
    assert interact("\x1b[200~test-key\x1b[201~\r", model_picker.ask_key, provider) == "test-key"
    assert interact("\r", model_picker.ask_key, dict(provider, ready=True)) == ""


def test_keyless_picker_can_retry_discovery_and_back_out(monkeypatch):
    selections = iter(["ollama", "ollama", None, None])
    notices = []
    requests = []
    def choose(title, rows, notice=""):
        notices.append(notice)
        return next(selections)

    def request(path):
        requests.append(path)
        if path == "/models":
            return [{"id": "ollama", "token_env": None, "ready": True}]
        assert path == "/models/ollama"
        if requests.count(path) == 1:
            raise RuntimeError("Ollama is offline")
        return [{"id": "ollama/local-chat"}]

    monkeypatch.setattr(model_picker, "choose", choose)
    model_picker.select_model(request, lambda message: None)
    assert "Ollama is offline" in notices
    assert requests == ["/models", "/models/ollama", "/models", "/models/ollama", "/models"]


def test_key_setup_selection_and_restart(tmp_path, monkeypatch):
    api = FastAPI()
    test_key = "demo-secret-for-fixture"
    observed = []
    @api.get("/v1/models")
    def models(req: Request):
        if req.headers.get("authorization") != "Bearer " + test_key:
            raise HTTPException(401)
        return {"data": [{"id": "org/chat", "supported_parameters": ["tools"]}]}

    @api.post("/v1/chat/completions")
    def complete(req: Request, body: dict):
        observed.append((req.headers["authorization"], body["model"]))
        return {"choices": [{"message": {"content": "ok"}}]}

    monkeypatch.delenv("NOVEX_TEST_MODEL_KEY", raising=False)
    monkeypatch.setenv("VOICE_AGENT_VIEWER_TOKEN", "v"*32)
    config = tmp_path / "agent.json"
    config_dir = tmp_path / "data"
    with serve(api) as url:
        entry = {"base_url": url + "/v1", "token_env": "NOVEX_TEST_MODEL_KEY"}
        config.write_text(json.dumps({"providers": {"fixture": entry, "separate": entry}}))
        harness = build_harness(config_dir, config)
        try:
            with TestClient(create_app(harness, {"local": "a"*32, "second": "b"*32}, worker=False)) as client:
                route = "/configuration/providers/fixture/key"
                for token in ("v"*32, "b"*32):
                    assert client.put(route, headers={"Authorization": "Bearer "+token}, json={"key": test_key}).status_code == 403
                assert client.put(route, json={"key": test_key}).status_code == 401
                client.headers["Authorization"] = "Bearer " + "a"*32
                error = client.put(route, json={"key": test_key + "\n"})
                assert error.status_code == 422 and test_key not in error.text
                picks = iter(["fixture", "fixture/org/chat"])
                monkeypatch.setattr(model_picker, "choose", lambda title, rows, *args: next(picks))
                monkeypatch.setattr(model_picker, "ask_key", lambda provider: test_key)
                def request(path, body=None, *, method=None):
                    res = client.request(method or ("POST" if body is not None else "GET"), path, json=body)
                    res.raise_for_status()
                    assert test_key not in res.text
                    return res.json()
                messages = []
                model_picker.select_model(request, messages.append)
                assert messages == ["Active model: fixture/org/chat"]
                assert request("/configuration")["model"] == "fixture/org/chat"
                assert not next(p["ready"] for p in request("/models") if p["id"] == "separate")
                assert harness.model.respond([{"role": "user", "content": "Hi"}], {})["content"] == "ok"
                assert observed == [("Bearer " + test_key, "org/chat")]
                assert os.environ.get("NOVEX_TEST_MODEL_KEY") is None
        finally:
            harness.store.close()
        saved, = (config_dir / "provider-keys").iterdir()
        if os.name == "nt":
            assert test_key.encode() not in saved.read_bytes()
        else:
            assert saved.stat().st_mode & 0o777 == 0o600
        restored = build_harness(config_dir, config)
        try:
            assert restored.model.catalog.models("fixture")[0]["id"] == "fixture/org/chat"
        finally:
            restored.store.close()
        entry["base_url"] = url + "/different-endpoint"
        config.write_text(json.dumps({"providers": {"fixture": entry}}))
        changed = build_harness(config_dir, config)
        try:
            assert not next(p["ready"] for p in changed.model.catalog.describe() if p["id"] == "fixture")
        finally:
            changed.store.close()
