from urllib.parse import urlsplit
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app


def test_signed_call_delivers_one_turn(tmp_path, monkeypatch):
    RequestValidator = pytest.importorskip("twilio.request_validator").RequestValidator
    harness = build_harness(tmp_path)
    sid = harness.start("local","UTC","s")["id"]
    base = "https://voice.example.test/webhooks/twilio/voice"
    secret = "test-call-signing-key"
    for key, value in {"VOICE_AGENT_TWILIO_URL":base,"VOICE_AGENT_TWILIO_SESSION":sid,
                       "VOICE_AGENT_TWILIO_CALL_SID":"CA-test","TWILIO_AUTH_TOKEN":secret}.items():
        monkeypatch.setenv(key,value)
    signer = RequestValidator(secret)
    with TestClient(create_app(harness, {"local":"x"*32}, worker=False)) as client:
        def post(url, form):
            dest = urlsplit(url)
            return client.post(dest.path + ("?"+dest.query if dest.query else ""), data=form,
                               headers={"X-Twilio-Signature":signer.compute_signature(url, form)})
        assert client.post("/webhooks/twilio/voice",data={"CallSid":"CA-test"}).status_code == 403
        assert post(base, {"CallSid":"wrong"}).status_code == 403
        first = post(base, {"CallSid":"CA-test"})
        action = ElementTree.fromstring(first.content).find("Gather").attrib["action"]
        for _ in range(2):
            assert post(action, {"CallSid":"CA-test","SpeechResult":"hello"}).status_code == 200
        assert harness.get("local",sid)["history"] == [{"role":"user","content":"hello"}]
