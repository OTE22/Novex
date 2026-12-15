"""The public address: sign-in links on the operator's domain, the edge guard, and remote turns that never run unattended."""
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from voice_agent.application.harness.permission_modes import standing_approval, upgrade_mode
from voice_agent.application.harness.remote import RemoteHarness
from voice_agent.config import public_origin
from voice_agent.presentation.api import create_app
from voice_agent.presentation.api.edge import REMOTE_BODY_BYTES, TURN_BODY_BYTES, FailureLimiter, host_name
from voice_agent.presentation.cli import local_launch, public_checks
from tests.integration.test_permission_modes import Scripted, editing_harness, set_mode

# Public deployments refuse short or repetitive tokens, so this one is random-looking.
TOKEN = "Zq4-Ht9_wK2mXv7LpR3sNb8yJc5dFg6A"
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


def test_a_public_service_refuses_weak_tokens(tmp_path, monkeypatch):
    from voice_agent.bootstrap import build_harness
    harness = build_harness(tmp_path)
    for weak in ("l" * 32, "abcabcabcabcabcabcabcabcabcabcab", "Zq4-Ht9_wK2mXv7LpR3sNb8y"):
        with pytest.raises(ValueError, match="at least 32 characters"):
            create_app(harness, {"local": weak}, worker=False, public_url=PUBLIC)
    # The same short token still works on a loopback-only service, as before.
    create_app(harness, {"local": "l" * 32}, worker=False)
    monkeypatch.setenv("VOICE_AGENT_VIEWER_TOKEN", "v" * 32)
    with pytest.raises(ValueError, match="at least 32 characters"):
        create_app(harness, {"local": TOKEN}, worker=False, public_url=PUBLIC)


def test_failed_sign_ins_slow_down_only_the_guessing_client(tmp_path):
    with edge_client(tmp_path, PUBLIC) as public:
        attacker = {"CF-Connecting-IP": "198.51.100.7"}
        operator = {"CF-Connecting-IP": "203.0.113.20", "Authorization": "Bearer " + TOKEN}
        # A signed-out page asking for its session is not a guess.
        for _ in range(15):
            assert public.get("/auth/session", headers=attacker).status_code == 401
        for _ in range(10):
            assert public.get("/sessions", headers={**attacker, "Authorization": "Bearer wrong"}).status_code == 401
        assert public.get("/sessions", headers={**attacker, "Authorization": "Bearer " + TOKEN}).status_code == 429
        assert public.get("/sessions", headers=attacker).headers["retry-after"] == "60"
        # Guesses with a forged cookie or the sign-in form count too, and sockets are closed.
        with pytest.raises(WebSocketDisconnect):
            with public.websocket_connect("/sessions/x/speech", headers=attacker) as socket:
                socket.receive_json()
        # The operator, on another address, is not locked out.
        assert public.get("/sessions", headers=operator).status_code == 200
        other = {"CF-Connecting-IP": "192.0.2.44", "Origin": PUBLIC}
        for _ in range(10):
            assert public.post("/auth/login", json={"token": "nope"}, headers=other).status_code == 401
        assert public.post("/auth/login", json={"token": TOKEN}, headers=other).status_code == 429
        cookie = {"CF-Connecting-IP": "192.0.2.45", "Cookie": "novex_session=forged"}
        assert [public.get("/sessions", headers=cookie).status_code for _ in range(11)][-1] == 429


def test_the_failure_limiter_recovers_and_stays_bounded():
    now = [0.0]
    limiter = FailureLimiter(burst=3, refill_seconds=6, clock=lambda: now[0], size=4)
    for _ in range(3):
        limiter.failed("a")
    assert limiter.blocked("a") and not limiter.blocked("b")
    now[0] += 6
    assert not limiter.blocked("a")
    for key in "bcdefg":
        limiter.failed(key)
    assert len(limiter.left) <= 4


def test_remote_request_bodies_are_limited(tmp_path):
    big = "x" * (REMOTE_BODY_BYTES + 1)
    auth = {"Authorization": "Bearer " + TOKEN}
    with edge_client(tmp_path, PUBLIC) as public:
        assert public.post("/sessions", content=big, headers={**auth, "Content-Type": "application/json"}).status_code == 413
        assert public.post("/sessions", content=b"{}", headers={**auth, "Content-Length": "abc"}).status_code == 400
        # A chunked body without a declared length is cut off at the limit and never parsed.
        chunks = (b"x" * 65536 for _ in range(REMOTE_BODY_BYTES // 65536 + 2))
        assert public.post("/sessions", content=chunks, headers={**auth, "Content-Type": "application/json"}).status_code == 400
    with edge_client(tmp_path, "http://127.0.0.1:8765") as local:
        # Local clients are not limited by the edge; the API still validates the body.
        assert local.post("/sessions", content=big, headers={**auth, "Content-Type": "application/json"}).status_code == 422


def test_a_signed_in_message_with_images_may_exceed_the_remote_limit(tmp_path):
    auth = {"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"}
    over = "x" * (REMOTE_BODY_BYTES + 1)
    with edge_client(tmp_path, PUBLIC) as public:
        # The API answers (unknown session or invalid JSON), so the edge let the body through.
        assert public.post("/sessions/missing/turns", content=over, headers=auth).status_code in (404, 422)
        assert public.post("/sessions/missing/turns", content=over,
                           headers={"Content-Type": "application/json"}).status_code == 413
        assert public.post("/sessions/missing/events", content=over, headers=auth).status_code == 413
        assert public.post("/sessions/missing/turns", content=b"{}",
                           headers={**auth, "Content-Length": str(TURN_BODY_BYTES + 1)}).status_code == 413


def test_a_phone_link_survives_a_preview_and_signs_in_through_the_public_address(tmp_path):
    with edge_client(tmp_path, PUBLIC) as public:
        path = public.post("/auth/link", json={}, headers={"Authorization": "Bearer " + TOKEN}).json()["path"]
        preview = public.get(path, follow_redirects=False)
        assert preview.status_code == 200 and "set-cookie" not in preview.headers
        # The confirmation page cannot be framed and may only post to its own origin.
        assert preview.headers["x-frame-options"] == "DENY" and "form-action 'self'" in preview.headers["content-security-policy"]
        page = public.get(path, follow_redirects=False)
        code = path.split("code=")[1]
        signed = public.post("/auth/open", content="code=" + code, follow_redirects=False,
                             headers={"Content-Type": "application/x-www-form-urlencoded", "Origin": PUBLIC})
        assert page.status_code == 200 and signed.status_code == 303 and signed.headers["location"] == "/"
        cookie = signed.headers["set-cookie"].lower()
        assert "secure" in cookie and "httponly" in cookie and "samesite=strict" in cookie
        assert public.get("/sessions").status_code == 200


def test_sign_in_links_can_be_shown_as_a_qr_code():
    url = PUBLIC + "/auth/open?code=abc"
    text = local_launch.show_link(url, False, PUBLIC, qr=True)
    assert text.splitlines()[-2] == url and "127.0.0.1" not in text and len(text.splitlines()) > 15
    assert text.rstrip().endswith("'Notify me on this device'.")
    loopback = local_launch.show_link("http://127.0.0.1:8765/auth/open?code=abc", False, None, qr=True)
    assert "VOICE_AGENT_PUBLIC_URL" in loopback
    assert local_launch.show_link(url, True, PUBLIC).startswith("Opened " + PUBLIC)


def test_public_sessions_do_not_inherit_the_checkout_before_or_after_the_first_turn(tmp_path):
    h, _, project = editing_harness(tmp_path, Scripted())
    h.workspace_folder = str(project)
    assert "shared_path" in h.start("local", "UTC", "local-new")
    assert "shared_path" not in RemoteHarness(h).start("local", "UTC", "remote-new")
    auth = {"Authorization": "Bearer " + TOKEN}
    app = create_app(h, {"local": TOKEN}, worker=False, public_url=PUBLIC, restrict_hosts=True)
    with TestClient(app, base_url=PUBLIC) as client:
        session = client.post("/sessions", headers=auth, json={"timezone": "UTC", "command_id": "edge-new"}).json()
        assert "shared_path" not in session
        path = f"/sessions/{session['id']}/turns"
        turn = client.post(path, headers=auth, json={"text": "hello", "revision": 0, "command_id": "hello"}).json()
        assert turn["remote_turn"] and "shared_path" not in turn
