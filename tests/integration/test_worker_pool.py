"""Several dispatchers share one journal: fenced claims, takeover, cross-replica cancel and destination binding."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Event, Thread
from time import sleep
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from voice_agent.bootstrap import build_agent, build_harness
from voice_agent.config import AgentConfig
from voice_agent.presentation.api import create_app


def pooled(tmp_path, model=None):
    h = build_agent(AgentConfig(user_skills=False, everyday_tools=False, worker_pool=True),
                    database=tmp_path / "pool.sqlite3", config_dir=tmp_path)
    h.model = model or SimpleNamespace(respond=lambda *_args, **_kw: {"content": "done"})
    return h


def test_pool_enables_fencing_without_quotas(tmp_path):
    h = pooled(tmp_path)
    try:
        assert h.store.fenced and h.store.command_limits is None
        sid = h.start("local", "UTC", "start")["id"]
        h.turn("local", sid, "hello", 0, "turn")
        with pytest.raises(RuntimeError, match="Claim"):
            h.dispatch_one()
    finally:
        h.store.close()


def test_one_worker_wins_and_a_superseded_worker_cannot_commit(tmp_path):
    a, b = pooled(tmp_path), pooled(tmp_path)
    try:
        sid = a.start("local", "UTC", "start")["id"]
        a.turn("local", sid, "hello", 0, "turn")
        with ThreadPoolExecutor(max_workers=2) as pool:
            claims = list(pool.map(lambda h: h.store.coordination.claim(), [a, b]))
        (job, stale), = [c for c in claims if c]
        with b.store._connection(write=True) as db:
            db.execute("UPDATE worker_claims SET expires=0")
        job2, current = b.store.coordination.claim()
        assert current != stale
        # The first worker resumes after a pause and tries to commit with its expired claim.
        a.dispatch_one(job, lease=stale)
        untouched = a.get("local", sid)
        assert untouched["status"] == "queued" and untouched["sequence"] == job[1]["sequence"]
        assert b.dispatch_one(job2, lease=current)
        b.store.coordination.release(sid, current)
        final = a.get("local", sid)
        assert final["status"] == "done" and final["message"] == "done"
        assert sum(m["role"] == "assistant" for m in final["history"]) == 1
    finally:
        a.store.close()
        b.store.close()


def test_cancel_through_another_replica_stops_the_running_worker(tmp_path):
    entered, release = Event(), Event()
    def respond(*_args, **_kw):
        entered.set()
        release.wait(10)
        return {"content": "too late"}
    worker = pooled(tmp_path, SimpleNamespace(respond=respond))
    replica = pooled(tmp_path)
    try:
        sid = replica.start("local", "UTC", "start")["id"]
        queued = replica.turn("local", sid, "long task", 0, "turn")
        job, token = worker.store.coordination.claim()
        outcome = []
        thread = Thread(target=lambda: outcome.append(worker.dispatch_one(job, lease=token)))
        thread.start()
        assert entered.wait(10)
        cancelled = replica.decide("local", sid, "cancel", queued["revision"], "stop")
        release.set()
        thread.join(10)
        assert len(outcome) == 1
        state = replica.get("local", sid)
        assert state["status"] == cancelled["status"] and state["message"] != "too late"
        assert all(m.get("content") != "too late" for m in state["history"])
    finally:
        release.set()
        worker.store.close()
        replica.store.close()


def test_two_pooled_services_complete_each_turn_once(tmp_path):
    first, second = pooled(tmp_path), pooled(tmp_path)
    token = "t" * 32
    with (TestClient(create_app(first, {"local": token}), headers={"Authorization": "Bearer " + token}) as one,
          TestClient(create_app(second, {"local": token}), headers={"Authorization": "Bearer " + token})):
        ids = []
        for n in range(6):
            sid = one.post("/sessions", json={"timezone": "UTC", "command_id": f"s{n}"}).json()["id"]
            one.post(f"/sessions/{sid}/turns", json={"text": "hi", "revision": 0, "command_id": f"t{n}"})
            ids.append(sid)
        for _ in range(200):
            states = [one.get("/sessions/" + sid).json() for sid in ids]
            if all(s["status"] == "done" for s in states):
                break
            sleep(.05)
        assert [s["status"] for s in states] == ["done"] * 6
        for sid in ids:
            events = one.get(f"/sessions/{sid}/events?after=0").json()
            assert sum(e["kind"] == "answered" for e in events) == 1
        assert one.get("/health/ready").status_code == 200


def test_approval_never_runs_on_a_changed_destination(tmp_path, provider):
    endpoint, calls = provider
    config = tmp_path / "agent.json"
    config.write_text(json.dumps({"servers": {"x": {"url": endpoint, "tools": {"add_note": "confirm"}}}}))
    h = build_harness(tmp_path, config)
    sid = h.start("u", "UTC", "start")["id"]
    h.turn("u", sid, '/tool x__add_note {"text":"one"}', 0, "turn")
    h.dispatch_one()
    state = h.get("u", sid)
    assert state["pending"]["boundary"] == "local MCP"
    h.decide("u", sid, "approve", state["revision"], "yes")
    h.store.close()
    # The operator repoints the connector before the approved call runs.
    config.write_text(json.dumps({"servers": {"x": {"url": endpoint.replace("127.0.0.1", "localhost"), "tools": {"add_note": "confirm"}}}}))
    moved = build_harness(tmp_path, config)
    try:
        moved.dispatch_one()
        after = moved.get("u", sid)
        assert after["status"] == "failed" and "changed" in after["message"]
        assert calls == []
    finally:
        moved.store.close()


def test_each_local_device_keeps_its_own_acknowledged_cursor(tmp_path):
    h = pooled(tmp_path)
    token = "c" * 32
    with TestClient(create_app(h, {"local": token}), headers={"Authorization": "Bearer " + token}) as api:
        sid = api.post("/sessions", json={"timezone": "UTC", "command_id": "s"}).json()["id"]
        api.post(f"/sessions/{sid}/turns", json={"text": "hi", "revision": 0, "command_id": "t"})
        path = f"/sessions/{sid}/cursor"
        assert api.put(path, params={"device": "laptop", "sequence": 2}).json() == {"sequence": 2}
        # Acknowledgements only move forward, and never past the committed journal.
        assert api.put(path, params={"device": "laptop", "sequence": 1}).json() == {"sequence": 2}
        assert api.put(path, params={"device": "laptop", "sequence": 10_000}).status_code == 409
        assert api.get(path, params={"device": "phone"}).json() == {"sequence": 0}
        assert api.get(path, params={"device": "../x"}).status_code == 422
        assert api.get("/sessions/missing/cursor", params={"device": "phone"}).status_code == 404
