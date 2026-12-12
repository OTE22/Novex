"""Start configured unattended tasks, such as nightly checks, through the same harness commands as a typed request."""
from datetime import datetime, timedelta, timezone
import logging
from zoneinfo import ZoneInfo

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# A run missed by more than this (the service was off at the time) is skipped, not started late.
GRACE = timedelta(hours=1)


def latest_slot(schedule, now):
    """The most recent scheduled time at or before ``now``, as an aware datetime in the schedule's zone."""
    zone = ZoneInfo(schedule.timezone)
    local = now.astimezone(zone)
    hour, minute = map(int, schedule.at.split(":"))
    for back in range(8):
        day = local.date() - timedelta(days=back)
        slot = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone)
        if slot <= local and DAYS[slot.weekday()] in schedule.days:
            return slot
    return None


class Scheduler:
    """Runs each configured schedule once per slot in a new operator session.

    Every step uses a command ID derived from the schedule name and slot, so a restart, a second check in the
    same slot or a competing dispatcher replays the stored result instead of starting a second run. The
    session's mode grants only what the schedule names; other actions wait for the operator's approval."""

    def __init__(self, harness, schedules, owner="local"):
        self.harness, self.schedules, self.owner = harness, list(schedules), owner
        self.started = set()

    def due(self, now=None):
        """Schedules whose latest slot is within the grace period and not yet started by this process."""
        now = now or datetime.now(timezone.utc)
        found = []
        for schedule in self.schedules:
            slot = latest_slot(schedule, now)
            if slot and now - slot < GRACE and (schedule.name, slot) not in self.started:
                found.append((schedule, slot))
        return found

    def run(self, now=None):
        """Start every due schedule; returns the started session IDs."""
        now = now or datetime.now(timezone.utc)
        self.started = {(name, slot) for name, slot in self.started if now - slot < 2 * GRACE}
        sessions = []
        for schedule, slot in self.due(now):
            try:
                sessions.append(self.launch(schedule, slot))
            except Exception as exc:
                logging.getLogger(__name__).warning("Schedule %s did not start (%s)", schedule.name, type(exc).__name__)
                continue
            self.started.add((schedule.name, slot))
        return sessions

    def launch(self, schedule, slot):
        """Create, name and set the mode of the slot's session, then send its prompt. Idempotent per slot."""
        harness, owner = self.harness, self.owner
        key = f"schedule:{schedule.name}:{slot.astimezone(timezone.utc):%Y%m%dT%H%MZ}"
        state = harness.start(owner, schedule.timezone, key + ":start")
        sid = state["id"]
        state = harness.manage(owner, sid, "rename", f"{schedule.name} {slot:%Y-%m-%d %H:%M}", state["revision"],
                               key + ":name")
        if schedule.mode != "manual":
            state = harness.manage(owner, sid, "mode", schedule.mode, state["revision"], key + ":mode")
        harness.submit(owner, sid, schedule.prompt, state["revision"], key + ":turn")
        logging.getLogger(__name__).info("Started schedule %s for %s", schedule.name, slot.isoformat())
        return sid
