"""Phone approvals: devices opt in, a waiting approval wakes them without content, and the decision goes
through the same revision-bound endpoint as every other client."""
from uuid import uuid4

from fastapi.testclient import TestClient

from voice_agent.application.approval_alerts import ApprovalAlerts
from voice_agent.presentation.api import create_app
from tests.integration.test_permission_modes import Scripted, editing_harness

TOKEN, OTHER, VIEWER = "l" * 32, "o" * 32, "v" * 32
SAME = {"Origin": "http://testserver"}
LOCAL = {"Authorization": "Bearer " + TOKEN}
FCM = "https://fcm.googleapis.com/fcm/send/phone-1"


def waiting_session(tmp_path):
    model = Scripted(("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new secret value"}))
    h, sid, project = editing_harness(tmp_path, model)
    h.turn("local", sid, "rename", h.get("local", sid)["revision"], uuid4().hex)
    assert h.dispatch_one()
    assert h.get("local", sid)["status"] == "awaiting_approval"
    return h, sid, project


def test_a_signed_in_phone_registers_sees_only_a_summary_and_approves_at_the_shown_revision(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_AGENT_VIEWER_TOKEN", VIEWER)
    h, sid, project = waiting_session(tmp_path)
    with TestClient(create_app(h, {"local": TOKEN, "other": OTHER}, worker=False)) as client:
        assert client.get("/notifications/key").status_code == 401
        # The read-only viewer can neither register nor see what waits.
        viewer = {"Authorization": "Bearer " + VIEWER}
        assert client.get("/notifications/key", headers=viewer).status_code == 403
        assert client.get("/notifications/pending", headers=viewer).status_code == 403
        assert client.post("/auth/login", json={"token": TOKEN}, headers=SAME).status_code == 200
        key = client.get("/notifications/key").json()
        assert len(key["key"]) == 87 and key["devices"] == 0 and key["delay"] == 20
        # Registration with the cookie must come from the page's own origin, and only to a push service.
        assert client.put("/notifications/subscription", json={"endpoint": FCM}).status_code == 403
        assert client.put("/notifications/subscription", json={"endpoint": "https://evil.example/x"},
                          headers=SAME).status_code == 422
        assert client.put("/notifications/subscription", json={"endpoint": FCM}, headers=SAME).json() == {"devices": 1}
        pending = client.get("/notifications/pending").json()["pending"]
        state = h.get("local", sid)
        assert pending == [{"session": sid, "revision": state["revision"], "tool": "repo__edit", "file": "app.py",
                            "title": state.get("title") or ""}]
        assert "secret" not in str(pending)
        # Another owner sees nothing of this session.
        assert client.get("/notifications/pending", headers={"Authorization": "Bearer " + OTHER}).json() == {"pending": []}
        # A decision at an older revision is refused and nothing runs.
        stale = client.post(f"/sessions/{sid}/decisions", headers=SAME,
                            json={"action": "approve", "revision": state["revision"] - 1, "command_id": "a0"})
        assert stale.status_code == 409 and (project / "app.py").read_text() == "value = 'old'\n"
        done = client.post(f"/sessions/{sid}/decisions", headers=SAME,
                           json={"action": "approve", "revision": state["revision"], "command_id": "a1"})
        assert done.status_code == 200 and done.json()["status"] == "approved"
        assert client.get("/notifications/pending").json() == {"pending": []}
        assert client.request("DELETE", "/notifications/subscription", json={"endpoint": FCM},
                              headers=SAME).json() == {"devices": 0}


def test_the_service_wakes_the_owners_phone_once_for_a_waiting_approval(tmp_path):
    h, sid, _ = waiting_session(tmp_path)
    h.store.coordination.subscribe("local", FCM)
    h.store.coordination.subscribe("other", FCM + "-other")
    woken = []
    phone = type("Phone", (), {"wake": lambda self, endpoint: woken.append(endpoint) or True})()
    alerts = ApprovalAlerts(h.store, phone, delay=0)
    revision = h.get("local", sid)["revision"]
    assert alerts.tick() == [(sid, revision)] and woken == [FCM]
    assert alerts.tick() == [] and woken == [FCM]


def test_the_service_worker_and_manifest_are_served_from_the_root(tmp_path):
    h, _, _ = waiting_session(tmp_path)
    with TestClient(create_app(h, {"local": TOKEN}, worker=False)) as client:
        worker = client.get("/sw.js")
        assert worker.status_code == 200 and "javascript" in worker.headers["content-type"]
        assert "/notifications/pending" in worker.text and "approve=1" in worker.text
        manifest = client.get("/manifest.webmanifest")
        assert manifest.status_code == 200 and manifest.json()["display"] == "standalone"
        assert 'rel="manifest"' in client.get("/").text
        assert client.get("/assets/dashboard/icon-192.png").status_code == 200
