"""Scheduled tasks start once per slot through the harness, survive restarts and grant only their mode."""
import asyncio
from datetime import datetime, timezone
import json

import pytest
from pydantic import ValidationError

from voice_agent.application.scheduler import Scheduler, latest_slot
from voice_agent.bootstrap import build_harness
from voice_agent.config import AgentConfig, ScheduleConfig
from voice_agent.infrastructure.workers.dispatch import dispatch_jobs

NIGHTLY = {"name": "nightly", "prompt": "Run the test suite and report failures.", "at": "02:00",
           "timezone": "Africa/Cairo", "mode": "accept-edits"}


def at(text):
    return datetime.fromisoformat(text).astimezone(timezone.utc)


class Model:
    def __init__(self):
        self.prompts = []

    def respond(self, messages, tools, emit=None):
        self.prompts.append(messages[-1]["content"])
        return {"content": "All checks passed."}


def harness_with(tmp_path, *schedules):
    config = tmp_path / "profile.json"
    config.write_text(json.dumps({"schedules": list(schedules)}))
    harness = build_harness(tmp_path / "data", config)
    harness.model = Model()
    return harness


def test_the_latest_slot_follows_the_zone_and_the_chosen_days():
    nightly = ScheduleConfig(**NIGHTLY)
    # 02:30 in Cairo is 00:30 UTC (UTC+2 in winter).
    assert latest_slot(nightly, at("2026-12-11T00:30:00+00:00")).isoformat() == "2026-12-11T02:00:00+02:00"
    assert latest_slot(nightly, at("2026-12-10T23:59:00+00:00")).isoformat() == "2026-12-10T02:00:00+02:00"
    weekdays = ScheduleConfig(**{**NIGHTLY, "days": ["mon"]})
    # Friday December 11, 2026: the latest Monday slot is December 7.
    assert latest_slot(weekdays, at("2026-12-11T00:30:00+00:00")).date().isoformat() == "2026-12-07"


def test_a_due_schedule_starts_one_named_session_in_its_mode_and_sends_the_prompt(tmp_path):
    harness = harness_with(tmp_path, NIGHTLY)
    scheduler = harness.scheduler
    [sid] = scheduler.run(at("2026-12-11T00:05:00+00:00"))
    # A later check in the same slot starts nothing new.
    assert scheduler.run(at("2026-12-11T00:20:00+00:00")) == []
    while harness.dispatch_one():
        pass
    state = harness.get("local", sid)
    assert state["name"] == "nightly 2026-12-11 02:00" and state["approval_mode"] == "accept-edits"
    assert state["status"] == "done" and harness.model.prompts == [NIGHTLY["prompt"]]
    assert [s["id"] for s in harness.sessions("local")] == [sid]
    harness.store.close()


def test_a_restart_inside_the_slot_replays_the_same_run_instead_of_starting_another(tmp_path):
    harness = harness_with(tmp_path, NIGHTLY)
    [sid] = harness.scheduler.run(at("2026-12-11T00:05:00+00:00"))
    # A fresh scheduler (after a restart) checks the same slot again: the stored command receipts answer.
    again = Scheduler(harness, harness.scheduler.schedules)
    assert again.run(at("2026-12-11T00:10:00+00:00")) == [sid]
    assert len(harness.sessions("local")) == 1
    harness.store.close()


def test_missed_slots_past_the_grace_period_are_skipped_and_the_next_day_runs(tmp_path):
    harness = harness_with(tmp_path, NIGHTLY)
    assert harness.scheduler.run(at("2026-12-11T03:30:00+00:00")) == []
    assert len(harness.scheduler.run(at("2026-12-12T00:01:00+00:00"))) == 1
    harness.store.close()


def test_schedules_are_validated_and_reported_in_the_configuration():
    with pytest.raises(ValidationError):
        ScheduleConfig(**{**NIGHTLY, "at": "25:00"})
    with pytest.raises(ValidationError):
        ScheduleConfig(**{**NIGHTLY, "timezone": "Mars/Olympus"})
    with pytest.raises(ValidationError):
        AgentConfig(schedules=[NIGHTLY, NIGHTLY])


def test_the_dispatcher_starts_due_schedules(tmp_path):
    harness = harness_with(tmp_path, NIGHTLY)
    calls = []
    harness.scheduler.run = lambda: calls.append("run") or []
    harness.retention_days = None

    async def once():
        stop = asyncio.Event()
        task = asyncio.create_task(dispatch_jobs(harness, stop, lambda: None))
        await asyncio.sleep(0.3)
        stop.set()
        await task

    asyncio.run(once())
    assert calls == ["run"]
    assert harness.profile["schedules"][0]["name"] == "nightly"
    harness.store.close()
