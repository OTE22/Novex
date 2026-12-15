import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from voice_agent.application.harness import context_messages
from voice_agent.application.harness.skill_manager import SkillManager
from voice_agent.bootstrap import build_harness
from voice_agent.evaluation import edit_distance, run_cases
from voice_agent.infrastructure.observability.opik import OpikExporter
from voice_agent.presentation.api import create_app


def test_memory_skills_compaction_and_offline_evaluation(tmp_path):
    harness = build_harness(tmp_path)
    harness.store.note("alice", "language", "Arabic")
    assert harness.store.notes("bob") == {}
    assert build_harness(tmp_path).store.notes("alice") == {"language": "Arabic"}
    harness.store.note("alice", "language", None)
    assert harness.store.notes("alice") == {}
    skill = tmp_path / "brief" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text("Use short answers.")
    manager = SkillManager(tmp_path)
    assert "Use short answers." in manager.instructions()
    skill.write_text("Use bullets.")
    assert "Use bullets." in manager.instructions()
    history = [{"role": "user", "content": "earlier " + "x" * 1000} for _ in range(80)]
    history.append({"role": "user", "content": "Use eleven."})
    context = context_messages({"timezone": "UTC", "history": history})
    assert len(context) < len(history)
    assert context[-1] == history[-1]
    assert "abbreviated" in context[1]["content"]
    cases = json.loads(Path("evals/regression/offline.json").read_bytes())
    assert all(row["passed"] for row in run_cases(cases, harness))
    assert edit_distance("one two".split(), "one".split()) == 1


def test_opik_payload_omits_content():
    exporter = OpikExporter("https://example.org/api/v1/private/traces/batch")
    exporter.submit({"id":"session", "sequence":1, "status":"done", "message":"private content"}, "answered")
    assert "private content" not in json.dumps(exporter.queue.get_nowait())


def test_web_workspace_and_verified_chat(tmp_path, monkeypatch):
    harness = build_harness(tmp_path)
    sid = harness.start("local", "UTC", "s")["id"]
    config = tmp_path / "agent.json"
    config.write_text(json.dumps({"channels":{"telegram":{"sender":"12","session":sid}}}))
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET","test-secret")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN","test-token")
    harness = build_harness(tmp_path, config)
    with TestClient(create_app(harness, {"local":"x"*32}, worker=False)) as client:
        assert "<title>Novex workspace</title>" in client.get("/").text
        assert client.get("/configuration", headers={"Authorization": "Bearer "+"x"*32}).json()["name"] == "Novex"
        assert client.get("/assets/app.js").is_success
        body = {"update_id":55,"message":{"from":{"id":12},"chat":{"type":"private","id":12},"text":"hello"}}
        assert client.post("/hooks/telegram",json=body).status_code == 403
        headers = {"x-telegram-bot-api-secret-token":"test-secret"}
        for _ in range(2):
            assert client.post("/hooks/telegram",json=body,headers=headers).is_success
        assert len(harness.get("local",sid)["history"]) == 1
        assert harness.store.link_cursor("telegram","12",sid,0) == 1
        assert harness.store.link_cursor("telegram","12",sid,2,advance=True) == 2
        with client.websocket_connect("/sessions/" + sid + "/speech") as ws:
            ws.send_json({"token":"wrong","rate":16000})
            assert ws.receive()["code"] == 1008


def test_artifact_extraction_and_scoped_download(tmp_path):
    from voice_agent.application.artifacts import extract_artifacts
    harness = build_harness(tmp_path)
    state = harness.start("alice","UTC","s")
    payload, records = extract_artifacts({"artifacts":[{"name":"result.txt","base64":"NDI="}]},"call")
    assert payload == {"artifacts":[{"id":"call-0","name":"result.txt","bytes":2}]}
    assert harness.store.advance("alice",state,state["sequence"],"tool_completed",records)
    with TestClient(create_app(harness,{"alice":"a"*32,"bob":"b"*32},worker=False)) as client:
        path = "/sessions/" + state["id"] + "/artifacts/call-0"
        assert client.get(path,headers={"Authorization":"Bearer "+"a"*32}).content == b"42"
        assert client.get(path,headers={"Authorization":"Bearer "+"b"*32}).status_code == 404


def test_the_workspace_page_versions_its_bundle_so_updates_are_not_served_from_cache(tmp_path):
    import re
    from fastapi.testclient import TestClient
    from voice_agent.bootstrap import build_harness
    from voice_agent.presentation.api import create_app
    harness = build_harness(tmp_path)
    try:
        page = TestClient(create_app(harness, {"local": "x" * 32})).get("/")
        assert page.headers["cache-control"] == "no-cache"
        assert re.search(r'src="/assets/dashboard/app\.js\?v=[0-9a-f]{12}"', page.text)
        assert re.search(r'href="/assets/dashboard/app\.css\?v=[0-9a-f]{12}"', page.text)
    finally:
        harness.store.close()
