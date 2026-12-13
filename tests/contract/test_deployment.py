"""Opt-in contract for an isolated PostgreSQL and Redis deployment."""
import asyncio
import os
from uuid import uuid4

import pytest

from voice_agent.infrastructure.persistence.sessions import SessionStore


@pytest.mark.skipif(not os.environ.get("HARNESS_TEST_PG"), reason="requires disposable PostgreSQL and Redis")
def test_postgres_and_redis_profile(tmp_path, monkeypatch):
    from voice_agent.bootstrap import build_harness

    monkeypatch.setenv("VOICE_AGENT_DATABASE_URL", os.environ["HARNESS_TEST_PG"])
    monkeypatch.setenv("VOICE_AGENT_REDIS_URL", os.environ["HARNESS_TEST_REDIS"])
    harness = build_harness(tmp_path)
    from voice_agent.infrastructure.workers.lease import dispatcher_lease
    with dispatcher_lease(harness.store.path) as check:
        check()
        with pytest.raises(RuntimeError):
            with dispatcher_lease(harness.store.path):
                pytest.fail("Second dispatcher acquired the database.")
    actor = uuid4().hex
    sid = harness.start(actor, "UTC", "start")["id"]
    harness.turn(actor, sid, "/tool unavailable {}", 0, "turn")
    assert harness.dispatch_one()
    assert harness.get(actor, sid)["status"] == "failed"
    assert harness.events(actor, sid, 2)[0]["kind"] == "failed"
    current = harness.get(actor, sid)
    rating = harness.submit(actor, sid, "/rate bad tools", current["revision"], "rate")
    assert rating["learning_result"]["items"][0]["status"] == "draft"
    assert harness.submit(actor, sid, "/learning", rating["revision"], "stats")["learning_result"]["ratings"] == {"bad": 1}
    harness.store.note(actor, "pref", "value")
    assert harness.store.notes(actor) == {"pref": "value"}
    assert harness.store.link_cursor("telegram", actor, sid, 1) == 1
    assert harness.store.link_cursor("telegram", actor, sid, 2, advance=True) == 2

    async def verify():
        async with harness.redis.pubsub() as subscriber:
            await subscriber.subscribe("voice-agent:events:" + sid)
            await subscriber.get_message(timeout=2)
            await harness.redis.publish("voice-agent:events:" + sid, "updated")
            assert (await subscriber.get_message(timeout=2))["data"] == b"updated"
        await harness.redis.aclose()
    asyncio.run(verify())
    harness.store.close()
