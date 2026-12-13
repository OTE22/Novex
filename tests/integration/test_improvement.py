"""Verify consent boundaries and train and exercise the synthetic task router without live providers."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from voice_agent.application.routing import train, classify
from voice_agent.bootstrap import build_agent, build_harness
from voice_agent.config import AgentConfig
from voice_agent.domain import Conflict
from voice_agent.infrastructure.llm.chat import ChatModel
from voice_agent.quality import candidates


DATA = Path(__file__).resolve().parents[2] / "evals" / "routing"


def test_ratings_are_prospective_revocable_and_aggregated(tmp_path):
    h = build_harness(tmp_path)
    h.model = SimpleNamespace(respond=lambda *_: {"content": "ok"})
    coord = h.store.coordination

    def rate(user, key):
        sid = h.start(user, "UTC", key+"start")["id"]
        h.submit(user, sid, "private text", 0, key+"turn", remote=True)
        assert h.dispatch_one()
        revision = h.get(user, sid)["revision"]
        rating = h.submit(user, sid, "/rate bad الجواب غلط private", revision, key+"rate",
                          remote=True, account_rating=True)
        assert rating["learning_result"]["reason"] == "accuracy"
        assert "private" not in str(rating["learning_result"])
        return sid, rating["revision"]

    try:
        rate("optout", "old")
        coord.consent("optout", True, 0)
        for i in range(4):
            owner = "user" + str(i)
            coord.consent(owner, True, 0)
            rate(owner, "main")
        rate("user1", "again")
        assert candidates(h.store.path)["candidates"] == []
        coord.consent("fifth", True, 0)
        sid, revision = rate("fifth", "main")
        case, = candidates(h.store.path)["candidates"]
        assert case["contributors"] == 5 and case["bad"] == 5 and case["review_required"]
        assert "private" not in str(case) and "user1" not in str(case)
        assert all(case["regression"]["selection_checks"].values())
        h.store.delete_session("fifth", sid, revision, "delete")
        assert not candidates(h.store.path)["candidates"]
        rate("fifth", "new")
        assert candidates(h.store.path)["candidates"]
        assert coord.consent("user1", False, 1) == {"revision": 2, "enabled": False}
        with pytest.raises(Conflict):
            coord.consent("user1", True, 0)
        assert not candidates(h.store.path)["candidates"]
    finally:
        h.store.close()


def test_classifier_reproducible_and_no_holdout_leakage():
    data = json.loads((DATA / "synthetic.json").read_text("utf-8"))
    model = train(data)
    assert model == json.loads((DATA / "candidate-v1.json").read_text("utf-8"))
    assert classify(model, "pytest code") == "coding"
    assert classify(model, "اشرح") == "explanation"
    assert classify(model, "???") is None
    duplicate = deepcopy(data)
    duplicate["holdout"]["coding"].append(data["train"]["coding"][0].upper())
    with pytest.raises(ValueError, match="duplicate"):
        train(duplicate)


def config(percent=100):
    return dict(model={"model": "base", "url": "http://localhost:9000/chat"},
                fallbacks=[{"model": "code", "url": "http://localhost:9001/chat"}],
                routing=dict(artifact="candidate-v1.json", percent=percent, local_only=True,
                             sha256=sha256((DATA/"candidate-v1.json").read_bytes()).hexdigest(),
                             scores=[dict(task="coding", selector=name, trials=10,
                                          passed=passes, usd=0.0, p95_ms=200)
                                     for name, passes in (("base", 8), ("code", 10))]))


@pytest.mark.parametrize("percent,expected", [(0, "base"), (100, "code")])
def test_live_harness_routes_only_configured_models(tmp_path, monkeypatch, percent, expected):
    called = []
    def respond(model, *args, **kwargs):
        called.append(model.selector)
        return {"content": "ok"}
    monkeypatch.setattr(ChatModel, "respond", respond)
    h = build_agent(AgentConfig(**config(percent)), config_dir=DATA, database=tmp_path/"test.db")
    try:
        sid = h.start("local", "UTC", "start")["id"]
        h.submit("local", sid, "debug the code", 0, "ask")
        assert h.dispatch_one()
        state = h.get("local", sid)
        assert state["status"] == "done", state
        assert called == [expected]
        assert state["last_routing"]["task"] == ("coding" if percent else "baseline")
        assert h.model.settings()["model"] == "base"
        with pytest.raises(ValueError, match="managed routing"):
            h.model.select("unapproved/model")
    finally:
        h.store.close()


@pytest.mark.parametrize("failure", ["remote", "digest", "unknown"])
def test_router_rejects_outside_policy(tmp_path, failure):
    cfg = config()
    if failure == "remote":
        cfg["fallbacks"][0]["url"] = "https://external.example/chat"
    if failure == "digest":
        cfg["routing"]["sha256"] = "0"*64
    if failure == "unknown":
        cfg["routing"]["scores"][0]["selector"] = "unregistered"
    with pytest.raises(ValueError):
        build_agent(AgentConfig(**cfg), config_dir=DATA, database=tmp_path/"test.db")
