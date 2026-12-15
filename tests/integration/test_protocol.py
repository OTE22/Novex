"""The versioned Novex protocol: one JSON-RPC handler over WebSocket and stdio, driving the same harness with
the same idempotency, ownership and revision checks as the HTTP API."""
import asyncio
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from voice_agent.presentation.api import create_app
from voice_agent.presentation.protocol import handler, models
from voice_agent.presentation.protocol.handler import HttpBackend, ProtocolConnection, serve_stdio
from tests.integration.test_permission_modes import Scripted, editing_harness

TOKEN, OTHER, VIEWER = "l" * 32, "o" * 32, "v" * 32
EDIT = ("repo__edit", {"path": "app.py", "old_text": "old", "new_text": "new"})


class Client:
    """A JSON-RPC client over the test WebSocket that keeps notifications it reads past."""

    def __init__(self, ws):
        self.ws, self.next_id, self.notes = ws, 0, []

    def request(self, method, params=None):
        self.next_id += 1
        self.ws.send_text(json.dumps({"id": self.next_id, "method": method, "params": params or {}}))
        while True:
            message = self.ws.receive_json()
            if message.get("id") == self.next_id:
                return message
            self.notes.append(message)

    def until(self, method, check=lambda params: True, limit=200):
        for note in list(self.notes):
            if note.get("method") == method and check(note["params"]):
                self.notes.remove(note)
                return note["params"]
        for _ in range(limit):
            message = self.ws.receive_json()
            if message.get("method") == method and check(message["params"]):
                return message["params"]
            self.notes.append(message)
        raise AssertionError(f"no {method} notification")


def started(tmp_path, *calls):
    h, sid, project = editing_harness(tmp_path, Scripted(*calls))
    app = create_app(h, {"local": TOKEN, "other": OTHER}, worker=False)
    return h, sid, project, TestClient(app)


def open_client(test_client, token=TOKEN):
    return test_client.websocket_connect("/protocol", headers={"Authorization": "Bearer " + token})


def test_the_socket_needs_a_token_and_initialize_with_the_same_major_version(tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_AGENT_VIEWER_TOKEN", VIEWER)
    h, sid, _, test_client = started(tmp_path)
    with pytest.raises(WebSocketDisconnect):
        with test_client.websocket_connect("/protocol") as ws:
            ws.receive_text()
    with pytest.raises(WebSocketDisconnect):
        with open_client(test_client, "x" * 32) as ws:
            ws.receive_text()
    with open_client(test_client) as ws:
        rpc = Client(ws)
        assert rpc.request("thread/list")["error"]["code"] == handler.NOT_INITIALIZED
        bad = rpc.request("initialize", {"protocolVersion": "2.0", "clientInfo": {"name": "t"}})
        assert bad["error"]["code"] == handler.UNSUPPORTED and bad["error"]["data"]["supported"] == ["1.0"]
        ok = rpc.request("initialize", {"protocolVersion": "1.3", "clientInfo": {"name": "t"}})["result"]
        assert ok["protocolVersion"] == models.PROTOCOL_VERSION and "approval/respond" in ok["capabilities"]["methods"]
        assert rpc.request("nope/nope")["error"]["code"] == handler.METHOD_NOT_FOUND
        assert rpc.request("thread/read", {"threadId": sid, "extra": 1})["error"]["code"] == handler.INVALID_PARAMS
        assert [t["id"] for t in rpc.request("thread/list")["result"]] == [sid]
    with open_client(test_client, OTHER) as ws:
        rpc = Client(ws)
        rpc.request("initialize", {"protocolVersion": "1.0", "clientInfo": {"name": "t"}})
        assert rpc.request("thread/read", {"threadId": sid})["error"]["code"] == handler.NOT_FOUND
    with open_client(test_client, VIEWER) as ws:
        rpc = Client(ws)
        assert rpc.request("initialize", {"protocolVersion": "1.0", "clientInfo": {"name": "t"}})[
            "result"]["capabilities"]["readOnly"] is True
        assert rpc.request("thread/read", {"threadId": sid})["result"]["id"] == sid
        refused = rpc.request("turn/start", {"threadId": sid, "text": "hi"})
        assert refused["error"]["code"] == handler.FORBIDDEN


def test_a_turn_streams_items_waits_for_approval_at_its_revision_and_completes(tmp_path):
    h, sid, project, test_client = started(tmp_path, EDIT)
    with open_client(test_client) as ws:
        rpc = Client(ws)
        rpc.request("initialize", {"protocolVersion": "1.0", "clientInfo": {"name": "t"}})
        assert rpc.request("thread/subscribe", {"threadId": sid})["result"]["id"] == sid
        key = uuid4().hex
        unsafe = rpc.request("turn/start", {"threadId": sid, "text": "change it", "requestKey": key})
        assert unsafe["error"]["code"] == handler.INVALID_PARAMS
        turn = {"threadId": sid, "text": "change it", "requestKey": key, "revision": h.get("local", sid)["revision"]}
        first = rpc.request("turn/start", turn)["result"]
        again = rpc.request("turn/start", turn)["result"]
        assert first == again
        assert first["items"][-1]["type"] == "userMessage" and first["items"][-1]["text"] == "change it"
        assert first["status"] == "queued"
        assert h.dispatch_one()
        asked = rpc.until("approval/requested")
        assert asked["item"]["tool"] == "repo__edit" and asked["item"]["status"] == "awaitingApproval"
        stale = rpc.request("approval/respond", {"threadId": sid, "revision": asked["revision"] - 1,
                                                 "decision": "approve"})
        assert stale["error"]["code"] == handler.CONFLICT
        assert (project / "app.py").read_text() == "value = 'old'\n"
        approved = rpc.request("approval/respond", {"threadId": sid, "revision": asked["revision"],
                                                    "decision": "approve"})
        assert approved.get("result", approved)["status"] == "approved", approved
        assert h.dispatch_one() and h.dispatch_one()
        done = rpc.until("turn/completed")
        assert done["status"] == "done"
        tool = rpc.until("item/completed", lambda p: p["item"]["type"] == "toolCall")["item"]
        assert tool["status"] == "completed" and tool["id"] == asked["item"]["id"]
        answer = rpc.until("item/completed", lambda p: p["item"]["type"] == "agentMessage")["item"]
        assert answer["text"] == "Finished."
        final = rpc.request("thread/read", {"threadId": sid})["result"]
        assert [i["type"] for i in final["items"]][-3:] == ["userMessage", "toolCall", "agentMessage"]
    assert (project / "app.py").read_text() == "value = 'new'\n"


def test_a_busy_connection_refuses_more_requests_instead_of_queueing():
    async def scenario():
        connection = ProtocolConnection(object(), "local")
        connection.in_flight = handler.MAX_IN_FLIGHT
        await connection.receive(json.dumps({"id": 7, "method": "thread/list"}))
        reply = connection.outgoing.get_nowait()
        assert reply == {"jsonrpc": "2.0", "id": 7, "error": {"code": -32001, "message": "Server overloaded; retry later."}}
        await connection.receive("{not json")
        assert connection.outgoing.get_nowait()["error"]["code"] == handler.PARSE_ERROR
        await connection.receive(json.dumps([{"id": 1, "method": "x"}]))
        assert connection.outgoing.get_nowait()["error"]["code"] == handler.INVALID_REQUEST
    asyncio.run(scenario())


def test_stdio_app_server_drives_the_service_through_its_http_api(tmp_path):
    h, sid, _, test_client = started(tmp_path)
    headers = {"Authorization": "Bearer " + TOKEN}

    def request(path, body=None):
        response = (test_client.post(path, json=body, headers=headers) if body is not None
                    else test_client.get(path, headers=headers))
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code}: {response.json().get('detail')}")
        return response.json()

    lines = [json.dumps({"id": 1, "method": "initialize",
                         "params": {"protocolVersion": "1.0", "clientInfo": {"name": "editor"}}}),
             json.dumps({"id": 2, "method": "thread/start", "params": {"requestKey": "k1"}}),
             json.dumps({"id": 3, "method": "thread/read", "params": {"threadId": sid}}),
             json.dumps({"id": 4, "method": "approval/respond",
                         "params": {"threadId": sid, "revision": 0, "decision": "approve"}})]
    written = []

    async def scenario():
        queue = iter(lines)
        async def reader():
            await asyncio.sleep(0.05)
            return next(queue, "")
        async def writer(text):
            written.append(json.loads(text))
        await serve_stdio(ProtocolConnection(HttpBackend(request), "local"), reader, writer)
    asyncio.run(scenario())
    by_id = {m["id"]: m for m in written}
    assert by_id[1]["result"]["protocolVersion"] == "1.0"
    assert by_id[2]["result"]["status"] == "ready" and by_id[2]["result"]["id"] != sid
    assert by_id[3]["result"]["id"] == sid
    assert by_id[4]["error"]["code"] in (handler.CONFLICT, handler.INVALID_PARAMS)


def test_the_schema_names_every_method_and_notification():
    document = models.schema()
    assert set(document["methods"]) == set(models.METHODS)
    assert set(document["notifications"]) == {"thread/status", "item/started", "item/completed",
                                              "approval/requested", "turn/completed"}
    json.dumps(document)
