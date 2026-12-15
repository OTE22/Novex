"""The web workspace signs in once and keeps an HttpOnly cookie instead of asking for the token on every load."""
import time

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from voice_agent.bootstrap import build_harness
from voice_agent.presentation.api import create_app
from voice_agent.presentation.api import browser_auth
from voice_agent.presentation.cli import local_launch

TOKEN, OTHER = "l" * 32, "o" * 32
SAME = {"Origin": "http://testserver"}


def client_for(tmp_path, token=TOKEN, **env):
    return TestClient(create_app(build_harness(tmp_path), {"local": token, "other": OTHER}, worker=False))


def test_a_pasted_token_becomes_an_httponly_cookie_that_survives_reloads(tmp_path):
    with client_for(tmp_path) as client:
        assert client.get("/sessions").status_code == 401
        assert client.post("/auth/login", json={"token": TOKEN}, headers={"Origin": "http://evil.test"}).status_code == 403
        assert client.post("/auth/login", json={"token": "x" * 32}, headers=SAME).status_code == 401
        signed = client.post("/auth/login", json={"token": TOKEN}, headers=SAME)
        assert signed.status_code == 200 and signed.json() == {"actor": "local", "readonly": False}
        cookie = signed.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie and TOKEN not in cookie
        # A reload sends only the cookie: reads work, and the session is renewed.
        assert client.get("/sessions").status_code == 200
        assert client.get("/auth/session").json()["actor"] == "local"
        # Changes made with the cookie must come from the page's own origin.
        start = {"command_id": "s1", "timezone": "UTC"}
        assert client.post("/sessions", json=start).status_code == 403
        assert client.post("/sessions", json=start, headers={"Origin": "http://evil.test"}).status_code == 403
        assert client.post("/sessions", json=start, headers=SAME).status_code == 200
        # An explicit bearer header still wins, so terminals and scripts are unchanged.
        assert client.get("/sessions", headers={"Authorization": "Bearer " + OTHER}).json() == []
        assert client.post("/auth/logout", headers=SAME).status_code == 200
        assert client.get("/sessions").status_code == 401


def test_terminal_links_open_once_expire_and_never_carry_the_token(tmp_path, monkeypatch):
    with client_for(tmp_path) as client:
        sid = client.post("/sessions", json={"command_id": "s", "timezone": "UTC"},
                          headers={"Authorization": "Bearer " + TOKEN}).json()["id"]
        assert client.post("/auth/link", json={}).status_code == 401
        assert client.post("/auth/link", json={"session": "../x"}, headers={"Authorization": "Bearer " + TOKEN}).status_code == 422
        link = client.post("/auth/link", json={"session": sid}, headers={"Authorization": "Bearer " + TOKEN}).json()
        assert TOKEN not in link["path"] and link["expires_in"] == 300
        code = link["path"].split("code=")[1].split("&")[0]
        form = {"Content-Type": "application/x-www-form-urlencoded", **SAME}
        # Opening the link only asks for confirmation, so a phone's link preview cannot use it up.
        for _ in range(2):
            page = client.get(link["path"], follow_redirects=False)
            assert page.status_code == 200 and "set-cookie" not in page.headers and 'action="/auth/open"' in page.text
            assert page.headers["referrer-policy"] == "same-origin" and page.headers["cache-control"] == "no-store"
            assert code in page.text and TOKEN not in page.text
        assert client.get("/sessions/" + sid).status_code == 401
        body = f"code={code}&session={sid}"
        assert client.post("/auth/open", content=body, headers={"Content-Type": form["Content-Type"]}).status_code == 403
        assert client.post("/auth/open", content=body, headers={**form, "Origin": "http://evil.test"}).status_code == 403
        opened = client.post("/auth/open", content=body, headers=form, follow_redirects=False)
        assert opened.status_code == 303 and opened.headers["location"] == "/?session=" + sid
        assert opened.headers["referrer-policy"] == "no-referrer"
        assert client.get("/sessions/" + sid).status_code == 200
        client.cookies.clear()
        # The same link is refused the second time, and so is a tampered one.
        again = client.post("/auth/open", content=body, headers=form, follow_redirects=False)
        assert again.headers["location"] == "/?signin=expired" and "set-cookie" not in again.headers
        assert client.get(link["path"], follow_redirects=False).headers["location"] == "/?signin=expired"
        assert client.get(link["path"].replace("code=e", "code=f"), follow_redirects=False).headers["location"] == "/?signin=expired"
        late = client.post("/auth/link", json={}, headers={"Authorization": "Bearer " + TOKEN}).json()["path"]
        real = time.time
        monkeypatch.setattr(browser_auth, "time", lambda: real() + 301)
        assert client.get(late, follow_redirects=False).headers["location"] == "/?signin=expired"
        late_code = late.split("code=")[1]
        assert client.post("/auth/open", content="code=" + late_code, headers=form,
                           follow_redirects=False).headers["location"] == "/?signin=expired"


def test_rotating_the_token_signs_every_browser_out(tmp_path):
    with client_for(tmp_path) as client:
        client.post("/auth/login", json={"token": TOKEN}, headers=SAME)
        cookie = client.cookies.get(browser_auth.COOKIE)
    with client_for(tmp_path / "next", token="n" * 32) as client:
        client.cookies.set(browser_auth.COOKIE, cookie)
        assert client.get("/sessions").status_code == 401


def test_viewer_cookies_stay_read_only_and_cannot_mint_links(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_AGENT_VIEWER_TOKEN", "v" * 32)
    with client_for(tmp_path) as client:
        assert client.post("/auth/login", json={"token": "v" * 32}, headers=SAME).json() == {"actor": "local", "readonly": True}
        assert client.get("/sessions").status_code == 200
        assert client.post("/sessions", json={"command_id": "s", "timezone": "UTC"}, headers=SAME).status_code == 403
        assert client.post("/auth/link", json={}).status_code == 401


def test_the_speech_socket_refuses_a_cookie_from_another_origin(tmp_path):
    with client_for(tmp_path) as client:
        client.post("/auth/login", json={"token": TOKEN}, headers=SAME)
        sid = client.post("/sessions", json={"command_id": "s", "timezone": "UTC"}, headers=SAME).json()["id"]
        with client.websocket_connect(f"/sessions/{sid}/speech", headers={"Origin": "http://evil.test"}) as socket:
            socket.send_json({"mode": "pipeline"})
            with pytest.raises(WebSocketDisconnect) as closed:
                socket.receive_json()
        assert closed.value.code == 1008


def test_the_cli_opens_a_link_instead_of_printing_the_token(monkeypatch):
    calls, opened = [], []
    def request(path, body):
        calls.append((path, body))
        return {"path": "/auth/open?code=abc&session=s1", "expires_in": 120}
    monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)
    assert local_launch.open_in_browser(request, "http://127.0.0.1:8765/", "s1") == (
        "http://127.0.0.1:8765/auth/open?code=abc&session=s1", True)
    assert calls == [("/auth/link", {"session": "s1"})] and opened
    assert local_launch.open_in_browser(request, "http://127.0.0.1:8765", launch=False)[1] is False
