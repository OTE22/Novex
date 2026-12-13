"""Exercise actual journal, delivery and HTTP paths without sending a message."""
import asyncio
import io
import json
from types import SimpleNamespace
from urllib.error import URLError
from urllib.request import Request

import httpx
import pytest
from fastapi.testclient import TestClient

from voice_agent.bootstrap import build_harness
from voice_agent.domain import Conflict
from voice_agent.infrastructure.persistence.sessions import SessionStore, pack_snapshot, unpack_snapshot
from voice_agent.presentation.api import create_app
from voice_agent.presentation.cli import commands
from voice_agent.presentation.webhooks.channels import Channels


@pytest.fixture
def linked(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "unused")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "unused")
    h = build_harness(tmp_path)
    h.model = SimpleNamespace(respond=lambda *_: {"content": "done"})
    sid = h.start("local", "UTC", "open")["id"]
    link = SimpleNamespace(sender="fixture", session=sid)
    h.channels = Channels([("telegram", link)], h)
    h.turn("local", sid, "test", 0, "turn")
    assert h.dispatch_one()
    yield h, link
    h.store.close()


def test_lost_commit_stops_resend_after_reopen(linked, monkeypatch):
    h, link = linked
    sends = []
    async def sent(*args):
        sends.append(args[-1])
    async def poll():
        await h.channels.deliver_link(None, "telegram", link, asyncio.Event())
    monkeypatch.setattr(h.channels, "send", sent)
    with monkeypatch.context() as patch:
        def fail(*args):
            raise OSError("write lost")
        patch.setattr(h.store, "finish_delivery", fail)
        with pytest.raises(OSError):
            asyncio.run(poll())
    h.store.close()
    h.store = SessionStore(h.store.path)
    with pytest.raises(RuntimeError):
        asyncio.run(poll())
    pending, = h.store.pending_deliveries()
    assert sends == ["done"]
    h.channels.degraded.add("telegram")
    for _ in range(2):
        h.channels.reconcile(pending["attempt"], "delivered")
    with pytest.raises(Conflict):
        h.channels.reconcile(pending["attempt"], "retry")
    asyncio.run(poll())
    assert sends == ["done"] and h.store.pending_deliveries() == []


def test_recover_transient_failure_and_detect_stopped_delivery(linked, monkeypatch):
    h, _ = linked
    calls = []
    async def transmit(*args):
        calls.append(args[-1])
        if len(calls) == 1:
            raise httpx.ConnectError("offline")
    monkeypatch.setattr(h.channels, "send", transmit)
    async def run():
        stop = asyncio.Event()
        task = asyncio.create_task(h.channels.deliver(stop))
        try:
            for _ in range(80):
                await asyncio.sleep(.05)
                if len(calls) == 2 and not h.channels.degraded:
                    break
            assert calls == ["done", "done"] and not h.channels.degraded
        finally:
            stop.set()
            await task
    asyncio.run(run())
    async def stopped(stop):
        return
    monkeypatch.setattr(h.channels, "deliver", stopped)
    with TestClient(create_app(h, {"local": "a" * 32})) as api:
        assert api.get("/health/ready").status_code == 503
        assert api.get("/health/live").status_code == 200


def test_storage_mixed_event_formats_and_receipt(tmp_path):
    h = build_harness(tmp_path)
    sid = h.start("local", "UTC", "open")["id"]
    text = "x" * 1900
    result = h.turn("local", sid, text, 0, "again")
    with h.store._connection(write=True) as db:
        rows = db.execute("SELECT * FROM events ORDER BY seq").fetchall()
        db.execute("UPDATE events SET state=? WHERE seq=1", (unpack_snapshot(rows[0]["state"]),))
        assert rows[1]["state"].startswith("z1:")
    h.store.close()
    h = build_harness(tmp_path)
    assert h.events("local", sid, 0)[-1]["state"] == result
    assert h.turn("local", sid, text, 0, "again") == result
    assert unpack_snapshot(pack_snapshot(text)) == text
    h.store.close()


def test_cli_repeats_identical_command_on_lost_ack(monkeypatch):
    sent = []
    def post(request, timeout):
        sent.append(request.data)
        if len(sent) == 1:
            raise URLError("response lost")
        return io.BytesIO(b'{"received":true}')
    monkeypatch.setattr(commands, "build_opener", lambda *_: SimpleNamespace(open=post))
    payload = json.dumps({"command_id": "one"}).encode()
    assert commands.read_response(Request("http://localhost/sessions", data=payload), True)["received"]
    assert sent == [payload, payload]
