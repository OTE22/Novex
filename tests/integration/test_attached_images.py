"""People can attach pictures and send long messages; the model sees the pictures for that request only."""
import base64
import json

import pytest
from fastapi.testclient import TestClient

from voice_agent.application.artifacts import user_images
from voice_agent.application.vision import ATTACHED, ATTACHED_OMITTED, without_images
from voice_agent.bootstrap import build_harness
from voice_agent.domain.entities.conversation_turn import MAX_TURN_CHARACTERS
from voice_agent.presentation.api import create_app

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode()
TOKEN = "a" * 32


class Recorder:
    def __init__(self):
        self.seen = []

    def respond(self, messages, tools, on_text=None):
        self.seen.append(messages)
        return {"content": "I see it."}


def images_in(messages):
    return [p for m in messages if isinstance(m.get("content"), list) for p in m["content"]
            if p.get("type") == "image_url"]


def test_images_are_validated():
    records, meta = user_images([{"media_type": "image/png", "data": PNG}], "key")
    assert meta[0]["name"] == "image-1.png" and records[0][0] == meta[0]["id"]
    assert user_images(None, "key") == ([], [])
    for bad in ([{"media_type": "image/gif", "data": PNG}], [{"media_type": "image/png", "data": "not base64!"}],
                [{"media_type": "image/png", "data": PNG}] * 5,
                [{"media_type": "image/png", "data": base64.b64encode(b"0" * (2 * 1024 * 1024 + 1)).decode()}]):
        with pytest.raises(ValueError):
            user_images(bad, "key")
    plain = without_images([{"role": "user", "content": [{"type": "text", "text": ATTACHED},
                                                         {"type": "image_url", "image_url": {"url": "x"}}]}])
    assert plain[0]["content"] == ATTACHED_OMITTED, "a model without vision says it cannot see the user's image"


def test_an_attached_image_reaches_the_model_once_and_a_retry_stores_nothing_twice(tmp_path):
    harness = build_harness(tmp_path)
    harness.model = model = Recorder()
    with TestClient(create_app(harness, {"local": TOKEN}, worker=False),
                    headers={"Authorization": "Bearer " + TOKEN}) as client:
        sid = client.post("/sessions", json={"timezone": "UTC", "command_id": "s"}).json()["id"]
        body = {"text": "what is wrong here?", "revision": 0, "command_id": "t1",
                "images": [{"media_type": "image/png", "data": PNG}]}
        first = client.post(f"/sessions/{sid}/turns", json=body)
        assert first.status_code == 200, first.text
        again = client.post(f"/sessions/{sid}/turns", json=body)
        assert again.json() == first.json(), "same command ID, same receipt"
        changed = client.post(f"/sessions/{sid}/turns", json={**body, "images": [
            {"media_type": "image/png", "data": base64.b64encode(b"other").decode()}]})
        assert changed.status_code == 409, "a retry key cannot carry different pictures"
        state = first.json()
        image = state["turn_images"][0]
        assert "images" not in state["history"][-1], "provider messages stay plain"
        assert state["attached_images"] == [{**image, "message": len(state["history"]) - 1}]
        assert client.get(f"/sessions/{sid}/artifacts/{image['id']}").content.startswith(b"\x89PNG")
        while harness.dispatch_one():
            pass
        assert len(images_in(model.seen[-1])) == 1 and any(
            m["content"][0]["text"] == ATTACHED for m in model.seen[-1] if isinstance(m["content"], list))
        revision = harness.get("local", sid)["revision"]
        follow = client.post(f"/sessions/{sid}/turns", json={"text": "thanks", "revision": revision,
                                                              "command_id": "t2"})
        assert follow.status_code == 200 and "turn_images" not in follow.json()
        assert follow.json()["attached_images"] == state["attached_images"], "clients keep showing it"
        while harness.dispatch_one():
            pass
        assert images_in(model.seen[-1]) == [], "the picture belongs to its own request"
        refused = client.post(f"/sessions/{sid}/turns", json={
            "text": "/verify", "revision": harness.get("local", sid)["revision"], "command_id": "t3",
            "images": [{"media_type": "image/png", "data": PNG}]})
        assert refused.status_code == 422 and "not to a command" in refused.json()["detail"]


def test_long_messages_are_accepted_whole(tmp_path):
    harness = build_harness(tmp_path)
    harness.model = model = Recorder()
    text = "Explain this log:\n" + "line of output\n" * ((MAX_TURN_CHARACTERS - 100) // 15)
    assert 2000 < len(text) <= MAX_TURN_CHARACTERS
    sid = harness.start("local", "UTC", "s")["id"]
    harness.submit("local", sid, text, 0, "long")
    while harness.dispatch_one():
        pass
    assert any(m.get("content") == text for m in model.seen[-1]), "the request is sent whole, not trimmed"
    with pytest.raises(ValueError):
        harness.submit("local", sid, "x" * (MAX_TURN_CHARACTERS + 1), harness.get("local", sid)["revision"], "too")


def test_the_terminal_attaches_an_image_to_the_next_message(tmp_path):
    import os
    import subprocess
    import sys
    from tests.conftest import serve
    harness = build_harness(tmp_path / "data")
    harness.model = model = Recorder()
    sid = harness.start("local", "UTC", "s")["id"]
    (tmp_path / "bug.png").write_bytes(base64.b64decode(PNG))
    (tmp_path / "notes.gif").write_bytes(b"GIF89a")
    commands = ["/attach notes.gif", "/attach", "/attach bug.png", "/attach", "what is wrong here?", "/attach",
                "/exit"]
    with serve(create_app(harness, {"local": TOKEN})) as base:
        result = subprocess.run([sys.executable, "-m", "voice_agent.cli", "resume", sid], cwd=tmp_path,
                                input="\n".join(commands) + "\n", text=True, capture_output=True, timeout=60,
                                env={**os.environ, "VOICE_AGENT_URL": base, "VOICE_AGENT_TOKEN": TOKEN,
                                     "NO_PROXY": "127.0.0.1"})
        deadline = __import__("time").monotonic() + 20
        while not model.seen and __import__("time").monotonic() < deadline:
            __import__("time").sleep(0.1)
    assert "Attach a PNG, JPEG or WebP image file." in result.stderr
    assert "No images attached." in result.stdout and "Attached bug.png (1 of 4)" in result.stdout
    assert "Attached to your next message: bug.png" in result.stdout
    assert result.stdout.count("No images attached.") == 2, "sent with the message, then cleared"
    assert [len(images_in(messages)) for messages in model.seen] == [1]
    assert len(harness.get("local", sid)["attached_images"]) == 1
