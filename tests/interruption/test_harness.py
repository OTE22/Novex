import json

import pytest

from voice_agent.bootstrap import build_harness
from voice_agent.domain import Conflict


def test_steering_and_write_approval(tmp_path, provider):
    endpoint, calls = provider
    config = tmp_path / "agent.json"
    config.write_text(json.dumps({"servers": {"notes": {"url": endpoint, "tools": {"add_note": "confirm"}}}}))
    harness = build_harness(tmp_path, config)
    sid = harness.start("alice", "UTC", "start")["id"]
    def turn(text, revision, key):
        harness.turn("alice", sid, text, revision, key)
        harness.dispatch_one()
        return harness.get("alice", sid)
    draft = turn('/tool notes__add_note {"text":"first"}', 0, "first")
    assert draft["status"] == "awaiting_approval"
    assert harness.dispatch_one(("alice", {**draft, "status": "approved"})) is False
    assert harness.get("alice", sid)["status"] == "awaiting_approval" and calls == []
    revised = turn('/tool notes__add_note {"text":"revised"}', draft["revision"], "second")
    with pytest.raises(Conflict):
        harness.decide("alice", sid, "approve", draft["revision"], "stale")
    assert calls == []
    receipt = harness.decide("alice", sid, "approve", revised["revision"], "yes")
    assert harness.dispatch_one(("alice", draft)) is False and calls == []
    harness.dispatch_one()
    assert harness.decide("alice", sid, "approve", revised["revision"], "yes") == receipt
    assert harness.get("alice", sid)["status"] == "done"
    assert calls == [("write", "revised")]
    invalid = turn('/tool notes__add_note {"text":1}', revised["revision"], "invalid")
    assert invalid["status"] == "failed"
    assert calls == [("write", "revised")]


def test_recovery_never_replays_ambiguous_external_write(tmp_path, provider):
    endpoint, calls = provider
    config = tmp_path / "agent.json"
    config.write_text(json.dumps({"servers": {"x": {"url": endpoint, "tools": {"add_note": "confirm"}}}}))
    harness = build_harness(tmp_path, config)
    sid = harness.start("u", "UTC", "start")["id"]
    harness.turn("u", sid, '/tool x__add_note {"text":"one"}', 0, "turn")
    harness.dispatch_one()
    state = harness.get("u", sid)
    state = harness.decide("u", sid, "approve", state["revision"], "yes")
    state["status"] = "executing"
    harness.store.advance("u", state, state["sequence"], "tool_started")
    harness.registry.invoke(harness.registry.discover()["x__add_note"], {"text": "one"})
    restarted = build_harness(tmp_path, config)
    restarted.store.recover()
    assert not restarted.dispatch_one()
    assert restarted.get("u", sid)["status"] == "uncertain"
    assert calls == [("write", "one")]


def test_restart_requires_revision_bound_reconciliation_and_drops_queued_actions(tmp_path, provider):
    from voice_agent.domain import Conflict
    import pytest
    endpoint, calls = provider
    config = tmp_path / "agent.json"
    config.write_text(json.dumps({"servers": {"x": {"url": endpoint, "tools": {"add_note": "confirm"}}}}))
    h = build_harness(tmp_path, config)
    try:
        sid = h.start("u", "UTC", "start")["id"]
        h.turn("u", sid, '/tool x__add_note {"text":"one"}', 0, "turn")
        assert h.dispatch_one()
        active = h.decide("u", sid, "approve", h.get("u", sid)["revision"], "approve")
        active.update(status="executing", tool_batch={"remaining": [active["pending"]]})
        assert h.store.advance("u", active, active["sequence"], "tool_started")
        h.store.recover()
        state = h.get("u", sid)
        assert state["status"] == "uncertain" and "tool_batch" not in state
        assert state["revision"] > active["revision"] and not h.dispatch_one()
        with pytest.raises(Conflict, match="reconcile"):
            h.turn("u", sid, "try again", state["revision"], "unsafe")
        with pytest.raises(Conflict):
            h.decide("u", sid, "reconcile", active["revision"], "stale")
        reviewed = h.decide("u", sid, "reconcile", state["revision"], "checked")
        assert reviewed == h.decide("u", sid, "reconcile", state["revision"], "checked")
        assert reviewed["status"] == "done" and reviewed["pending"] is None and not h.dispatch_one()
        assert h.turn("u", sid, "new task", reviewed["revision"], "next")["status"] == "queued"
        assert calls == []
    finally:
        h.store.close()
