import pytest
from fastapi.testclient import TestClient

from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app
from voice_agent.infrastructure.workers.lease import dispatcher_lease


def test_end_fences_stale_dispatch_and_allows_receipt_replay(tmp_path):
    harness = build_harness(tmp_path)
    with TestClient(create_app(harness, {"local": "x"*32}, worker=False),
                    headers={"Authorization": "Bearer " + "x"*32}) as client:
        assert client.get("/health/ready").json() == {"status": "ready", "schema": 1}
        sid = client.post("/sessions", json={"timezone":"UTC","command_id":"start"}).json()["id"]
        path = "/sessions/" + sid
        old = client.post(path + "/turns", json={"revision":0,"command_id":"turn","text":"old"}).json()
        command = {"revision": 1, "command_id": "end"}
        ended = client.post(path + "/end", json=command).json()
        assert ended["status"] == "ended"
        assert client.post(path + "/end", json=command).json() == ended
        harness.dispatch_one(("local", old))
        assert client.get(path).json() == ended
        assert client.post(path+"/turns", json={"revision":2,"command_id":"late","text":"new"}).status_code == 409
        assert client.get(path+"/events").json()[-1]["kind"] == "session_ended"


def test_dispatcher_exclusive_and_recoverable(tmp_path):
    db = tmp_path / "agent.db"
    with dispatcher_lease(db):
        with pytest.raises(RuntimeError):
            with dispatcher_lease(db):
                pytest.fail("Second dispatcher acquired a live lease.")
    with dispatcher_lease(db):
        pass
