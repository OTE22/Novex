"""The public address: sign-in links on the operator's domain, the edge guard, and remote turns that never run unattended."""
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from voice_agent.application.harness.permission_modes import standing_approval, upgrade_mode
from voice_agent.application.harness.remote import RemoteHarness
from voice_agent.config import public_origin
from voice_agent.presentation.api import create_app
from voice_agent.presentation.api.edge import host_name
from voice_agent.presentation.cli import local_launch, public_checks
from tests.integration.test_permission_modes import Scripted, editing_harness, set_mode

TOKEN = "l" * 32
PUBLIC = "https://novex.example.com"


def test_public_origin_accepts_only_an_https_origin():
    assert public_origin("https://Novex.Example.com/") == PUBLIC
    assert public_origin("https://novex.example.com:443") == PUBLIC
    assert public_origin("https://novex.example.com:8443") == "https://novex.example.com:8443"
    assert public_origin("") is None and public_origin(None) is None
    for bad in ("http://novex.example.com", "https://novex.example.com/app", "https://u:p@novex.example.com",
                "https://novex.example.com/?x=1", "https://127.0.0.1", "https://localhost", "novex.example.com"):
        with pytest.raises(ValueError):
            public_origin(bad)
    assert [host_name(h) for h in ("127.0.0.1:8765", "[::1]:8765", "Novex.Example.com", "::1")] == [
        "127.0.0.1", "::1", "novex.example.com", "::1"]


def test_sign_in_links_open_on_the_public_origin(tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)
    request = lambda path, body: {"path": "/auth/open?code=abc", "expires_in": 120}
    url, _ = local_launch.open_in_browser(request, "http://127.0.0.1:8765", None, True, PUBLIC)
    assert url == PUBLIC + "/auth/open?code=abc" and opened == [url]
    (tmp_path / ".env").write_text("VOICE_AGENT_PUBLIC_URL=https://novex.example.com/\n")
    monkeypatch.delenv("VOICE_AGENT_PUBLIC_URL", raising=False)
    assert local_launch.public_url(tmp_path) == PUBLIC
    monkeypatch.setenv("VOICE_AGENT_PUBLIC_URL", "http://insecure.example.com")
    with pytest.raises(ValueError):
        local_launch.public_url(tmp_path)


def edge_client(tmp_path, base_url):
    from voice_agent.bootstrap import build_harness
    app = create_app(build_harness(tmp_path), {"local": TOKEN}, worker=False, public_url=PUBLIC, restrict_hosts=True)
    return TestClient(app, base_url=base_url)


def test_the_edge_serves_known_hosts_and_hides_docs_from_the_internet(tmp_path):
    with edge_client(tmp_path, "http://127.0.0.1:8765") as local:
        assert local.get("/openapi.json").status_code == 200
        page = local.get("/")
        assert "default-src 'self'" in page.headers["content-security-policy"]
        assert page.headers["x-frame-options"] == "DENY" and page.headers["x-content-type-options"] == "nosniff"
        assert "strict-transport-security" not in page.headers
        # DNS rebinding: an unknown name pointing at the service is refused, for pages and sockets alike.
        assert local.get("/", headers={"Host": "attacker.example"}).status_code == 421
        with pytest.raises(WebSocketDisconnect):
            with local.websocket_connect("/sessions/x/speech", headers={"Host": "attacker.example"}) as socket:
                socket.receive_json()
        # A proxy in front of loopback makes the request remote.
        assert local.get("/openapi.json", headers={"CF-Connecting-IP": "203.0.113.9"}).status_code == 404
    with edge_client(tmp_path, PUBLIC) as public:
        assert public.get("/openapi.json").status_code == 404 and public.get("/docs").status_code == 404
        assert public.get("/sessions").status_code == 401
        assert public.get("/health/live").headers["strict-transport-security"] == "max-age=31536000"
        # The API's own pages and JSON never carry the HTML page policy.
        assert "content-security-policy" not in public.get("/health/live").headers


def test_turns_through_the_public_address_never_run_unattended(tmp_path):
    model = Scripted(("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"}),
                     ("repo__edit", {"path": "app.py", "old_text": "new", "new_text": "newer"}))
    h, sid, project = editing_harness(tmp_path, model)
    set_mode(h, sid, "auto")
    app = create_app(h, {"local": TOKEN}, worker=False, public_url=PUBLIC, restrict_hosts=True)
    auth = {"Authorization": "Bearer " + TOKEN}
    with TestClient(app, base_url=PUBLIC) as client:
        state = client.post(f"/sessions/{sid}/turns", headers=auth,
                            json={"text": "rename", "revision": h.get("local", sid)["revision"], "command_id": "r1"}).json()
        assert state["remote_turn"] is True
    assert h.dispatch_one()
    state = h.get("local", sid)
    # Auto mode would have approved this edit; a remote turn waits for a person and offers no mode switch.
    assert state["status"] == "awaiting_approval" and "approval" not in state["pending"]
    assert not state["pending"].get("upgrade") and (project / "app.py").read_text() == "value = 'old'\n"
    h.decide("local", sid, "cancel", state["revision"], uuid4().hex)
    # The same request typed locally runs under the standing mode again.
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        client.post(f"/sessions/{sid}/turns", headers=auth,
                    json={"text": "rename", "revision": h.get("local", sid)["revision"], "command_id": "r2"})
    assert h.dispatch_one() and h.get("local", sid)["status"] == "approved"


def test_messaging_phone_and_speech_turns_are_remote(tmp_path):
    h, sid, _ = editing_harness(tmp_path, Scripted())
    assert h.get("local", sid).get("remote_turn") is None
    view = RemoteHarness(h)
    assert view.turn("local", sid, "hi", h.get("local", sid)["revision"], "k1")["remote_turn"] is True
    assert view.submit("local", sid, "hi", h.get("local", sid)["revision"], "k2")["remote_turn"] is True
    assert view.get("local", sid)["id"] == sid
    assert h.turn("local", sid, "hi", h.get("local", sid)["revision"], "k3")["remote_turn"] is False
    remote = {"approval_mode": "auto", "remote_turn": True}
    edit = {"tool": "repo__edit", "policy": "confirm", "arguments": {}}
    assert standing_approval(remote, edit) is None and upgrade_mode(remote, edit) is None
    assert standing_approval(remote, {"tool": "repo__read", "policy": "read", "arguments": {}}) == "read"


def test_doctor_reports_what_the_public_address_exposes(monkeypatch):
    access = (302, "team.cloudflareaccess.com")
    answers = {"/health/live": (200, None), "/openapi.json": (404, None), "/sessions": (401, None),
               "/hooks/whatsapp": (403, None)}
    monkeypatch.setattr(public_checks, "_probe", lambda url: answers[url.split("?")[0].removeprefix(PUBLIC)])
    report = public_checks.check_public(PUBLIC)
    assert all(item["ok"] for item in report.values())
    answers.update({"/openapi.json": (200, None), "/hooks/whatsapp": access})
    report = public_checks.check_public(PUBLIC)
    assert not report["api_docs_hidden"]["ok"] and "Bypass" in report["webhook"]["detail"]
    answers.update({"/health/live": access, "/openapi.json": access, "/sessions": access, "/hooks/whatsapp": (404, None)})
    report = public_checks.check_public(PUBLIC)
    assert all(item["ok"] for item in report.values()) and "Access" in report["reachable"]["detail"]
    answers["/health/live"] = (None, "connection refused")
    assert not public_checks.check_public(PUBLIC)["reachable"]["ok"]
