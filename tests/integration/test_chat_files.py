import json
import os
from uuid import uuid4

from fastapi.testclient import TestClient

from voice_agent.bootstrap import build_harness
from voice_agent.infrastructure.chat_files import ChatFileRegistry, select_path
from voice_agent.presentation.api import create_app


def test_operator_shares_switches_and_clears_one_chat(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_AGENT_VIEWER_TOKEN", "v" * 32)
    config = tmp_path / "profile.json"
    config.write_text('{"chat_file_browsing":true}')
    directory = tmp_path / "code with spaces"
    directory.mkdir()
    source = directory / "demo.py"
    source.write_text("print(42)")
    h = build_harness(tmp_path, config)
    with TestClient(create_app(h, {"local": "l" * 32, "other": "o" * 32}, worker=False)) as client:
        client.headers["Authorization"] = "Bearer " + "l" * 32
        def start(key):
            return client.post("/sessions", json={"command_id": key, "timezone": "UTC"}).json()["id"]
        sid, second = start("first"), start("second")
        path = "/sessions/" + sid + "/turns"
        def send(text):
            return client.post(path, json={"command_id": uuid4().hex, "text": text, "revision": h.get("local", sid)["revision"]})
        def catalog(session):
            return {item["name"]: item["policy"] for item in client.get("/tools", params={"session": session}).json()}
        share = {"command_id": "share", "revision": 0, "text": f'/repo "{source}"'}
        state = client.post(path, json=share).json()
        assert state == client.post(path, json=share).json() and state["shared_path"]["kind"] == "file"
        assert catalog(sid) == {"repo__read": "read"} and catalog(second) == {}
        assert send("/tool repo__read {}").is_success
        assert h.dispatch_one() and h.dispatch_one()
        assert json.loads(h.get("local", sid)["message"])["text"] == "print(42)"
        folder_message = str(directory) if os.name == "nt" else "/repo " + str(directory)
        assert send(folder_message).json()["shared_path"]["kind"] == "folder"
        assert catalog(sid) == {"repo__ls": "read", "repo__read": "read", "wiki__search": "read",
                                "wiki__read": "read", "wiki__links": "read", "wiki__lint": "read"}
        assert send("/tool repo__ls {}").is_success
        assert h.dispatch_one() and h.dispatch_one()
        assert "demo.py" in json.dumps(json.loads(h.get("local", sid)["message"])["entries"])
        assert client.post(path, json={**share, "command_id": "stale"}).status_code == 409
        assert send("/repo --clear").is_success and catalog(sid) == {}
        for token in ("v", "o"):
            assert client.post(path, json=share, headers={"Authorization":"Bearer " + token * 32}).status_code == 403
        # Transcribed, webhook and embedded turns do not select host files.
        current = h.get("local", second)
        assert "shared_path" not in h.turn("local", second, share["text"], current["revision"], "ordinary")


def test_reader_bounds_paths_and_utf8_pages(tmp_path):
    root = tmp_path / "code"
    root.mkdir()
    source = root / "data.txt"
    contents = "a" * 5999 + "文" + "abc"
    source.write_text(contents, encoding="utf-8")
    reader = ChatFileRegistry(None, select_path(str(root)))
    def read(path, offset=0):
        return reader.invoke(reader.tools["repo__read"], {"path":path, "offset":offset})
    first = read("data.txt")
    second = read("data.txt", first["next_offset"])
    assert first["text"] + second["text"] == contents and second["next_offset"] is None
    outside = tmp_path / "sibling.txt"
    outside.write_text("outside")
    for path in ("../sibling.txt", str(outside), "/outside", "..\\sibling.txt"):
        assert "error" in read(path)
    single = ChatFileRegistry(None, select_path(str(source)))
    assert "error" in single.invoke(single.tools["repo__read"], {"path": "sibling.txt"})
    (root / "binary").write_bytes(b"binary\x00data")
    assert "error" in read("binary")
    assert "repo__ls" in read(".")["error"]
    try:
        (root / "link").symlink_to(outside)
    except OSError:
        return
    assert "error" in read("link")
