"""Measure journal size, replay and backup restore for a 100-turn session with compressed snapshots."""
import json
import random
import sqlite3
from time import perf_counter

from voice_agent.bootstrap import build_harness
from voice_agent.infrastructure.persistence.sessions import SessionStore, unpack_snapshot

WORDS = ("session revision approval worker journal snapshot provider sandbox replay compaction "
         "receipt cursor delivery budget subagent knowledge permission region device harness "
         "python test failure retry lease token fixture model tool argument schema").split()


def synthetic_reply(rng, turn):
    return f"Turn {turn}: " + " ".join(rng.choice(WORDS) + str(rng.randrange(1000)) for _ in range(60))


def grow(harness, turns=100):
    rng = random.Random(7)
    sid = harness.start("local", "UTC", "growth")["id"]
    for turn in range(turns):
        state = harness.get("local", sid)
        state["history"] = state["history"] + [
            {"role": "user", "content": f"Question {turn}"},
            {"role": "assistant", "content": synthetic_reply(rng, turn)}]
        assert harness.store.advance("local", state, state["sequence"], "synthetic_turn")
    return sid


def test_hundred_turn_journal_compresses_replays_and_restores(tmp_path):
    harness = build_harness(tmp_path)
    try:
        sid = grow(harness)
        with sqlite3.connect(harness.store.path) as db:
            stored = [row[0] for row in db.execute("SELECT state FROM events WHERE session=? ORDER BY seq", (sid,))]
        raw = sum(len(unpack_snapshot(value)) for value in stored)
        packed = sum(len(value) for value in stored)
        final = json.loads(unpack_snapshot(stored[-1]))
        started = perf_counter()
        replayed, after = [], 0
        while batch := harness.store.events("local", sid, after):
            replayed += batch
            after = batch[-1]["sequence"]
        replay_ms = (perf_counter() - started) * 1000
        assert len(stored) == len(replayed) == 101
        assert len(final["history"]) == 200
        # Each snapshot compresses independently; the journal stays quadratic but much smaller.
        assert packed < 0.6 * raw
        backup = tmp_path / "backup.sqlite3"
        with sqlite3.connect(harness.store.path) as source, sqlite3.connect(backup) as target:
            source.backup(target)
    finally:
        harness.store.close()
    restored = SessionStore(backup)
    try:
        assert restored.get("local", sid) == final
        assert [e["sequence"] for e in restored.events("local", sid, 0)][-1] == 101
    finally:
        restored.close()
    print(f"\njournal raw={raw} stored={packed} ratio={packed / raw:.3f} "
          f"final_snapshot={len(unpack_snapshot(stored[-1]))} replay_ms={replay_ms:.1f}")
