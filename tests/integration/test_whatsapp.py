"""Verify signed external steering is visible in the same session as an API turn."""
import hashlib
import hmac
import json

from fastapi.testclient import TestClient

from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app


def test_signed_whatsapp_steers_once_and_fences_pending_work(tmp_path, monkeypatch):
    initial = build_harness(tmp_path)
    sid = initial.start("local", "UTC", "start")["id"]
    previous = initial.turn("local", sid, "original", 0, "first")
    initial.store.close()
    for key in ("WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN", "WHATSAPP_TOKEN",
                "WHATSAPP_PHONE_ID", "WHATSAPP_GRAPH_VERSION"):
        monkeypatch.setenv(key, "fixture")
    config = tmp_path / "agent.json"
    config.write_text(json.dumps({"channels":{"whatsapp":{"sender":"1234","session":sid}}}))
    harness = build_harness(tmp_path, config)
    with TestClient(create_app(harness, {"local":"x"*32}, worker=False)) as client:
        message = {"type":"text", "id":"unique", "from":"1234", "text":{"body":"correction from WhatsApp"}}
        body = json.dumps({"entry":[{"changes":[{"value":{"metadata":{"phone_number_id":"fixture"},
                           "messages":[message]}}]}]}).encode()
        assert client.post("/hooks/whatsapp", content=body).status_code == 403
        sig = hmac.new(b"fixture", body, hashlib.sha256).hexdigest()
        for _ in range(2):
            assert client.post("/hooks/whatsapp", content=body,
                               headers={"x-hub-signature-256":"sha256="+sig}).is_success
        harness.dispatch_one(("local",previous))
        client.headers["Authorization"] = "Bearer " + "x"*32
        state = client.get("/sessions/"+sid).json()
        assert [event["content"] for event in state["history"]] == ["original", "correction from WhatsApp"]
        assert state["revision"] == 2 and state["status"] == "queued"
