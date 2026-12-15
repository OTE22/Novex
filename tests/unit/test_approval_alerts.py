"""Approval notifications: once per waiting approval, only after the delay, only to the owner's devices."""
from voice_agent.application.approval_alerts import ApprovalAlerts, pending_summary
from voice_agent.infrastructure.persistence.sessions import SessionStore

FCM = "https://fcm.googleapis.com/fcm/send/"


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Phone:
    def __init__(self, gone=()):
        self.woken, self.gone = [], set(gone)

    def wake(self, endpoint):
        self.woken.append(endpoint)
        return endpoint not in self.gone


class Store:
    """The session store's coordination tables, with approvals set directly."""

    def __init__(self, path):
        self.real = SessionStore(path)
        self.coordination = self.real.coordination
        self.waiting = []

    def awaiting_approvals(self, owner=None):
        return [(o, s) for o, s in self.waiting if owner in (None, o)]


def waiting(sid, revision, path="src/app.py"):
    return {"id": sid, "revision": revision, "title": "Fix it",
            "pending": {"id": "c" + str(revision), "tool": "repo__edit",
                        "arguments": {"path": path, "old_text": "secret", "new_text": "x"}}}


def test_an_approval_is_announced_once_after_the_delay_and_never_when_answered_first(tmp_path):
    store, phone, clock = Store(tmp_path / "s.db"), Phone(), Clock()
    store.coordination.subscribe("local", FCM + "a")
    alerts = ApprovalAlerts(store, phone, delay=20, clock=clock)
    store.waiting = [("local", waiting("s1", 4))]
    assert alerts.tick() == [] and phone.woken == []
    clock.now = 21
    assert alerts.tick() == [("s1", 4)] and phone.woken == [FCM + "a"]
    clock.now = 60
    assert alerts.tick() == [] and len(phone.woken) == 1
    # Answered at the keyboard within the delay: never announced.
    store.waiting = [("local", waiting("s2", 1))]
    clock.now = 70
    alerts.tick()
    store.waiting = []
    clock.now = 100
    assert alerts.tick() == [] and len(phone.woken) == 1
    # A new revision of the same session is a new approval.
    store.waiting = [("local", waiting("s1", 6))]
    alerts.tick()
    clock.now = 130
    assert alerts.tick() == [("s1", 6)]


def test_a_restart_does_not_announce_again_and_other_owners_devices_stay_quiet(tmp_path):
    store, phone, clock = Store(tmp_path / "s.db"), Phone(), Clock()
    store.coordination.subscribe("local", FCM + "mine")
    store.coordination.subscribe("other", FCM + "theirs")
    store.waiting = [("local", waiting("s1", 3))]
    ApprovalAlerts(store, phone, delay=0, clock=clock).tick()
    assert phone.woken == [FCM + "mine"]
    ApprovalAlerts(store, phone, delay=0, clock=clock).tick()
    assert phone.woken == [FCM + "mine"]


def test_an_owner_without_devices_is_not_marked_and_a_gone_device_is_forgotten(tmp_path):
    store, clock = Store(tmp_path / "s.db"), Clock()
    store.waiting = [("local", waiting("s1", 3))]
    phone = Phone(gone={FCM + "old"})
    alerts = ApprovalAlerts(store, phone, delay=0, clock=clock)
    assert alerts.tick() == []
    store.coordination.subscribe("local", FCM + "old")
    store.coordination.subscribe("local", FCM + "new")
    assert alerts.tick() == [("s1", 3)]
    assert store.coordination.subscriptions("local") == [FCM + "new"]


def test_the_summary_names_the_tool_and_file_but_never_the_arguments():
    summary = pending_summary(waiting("s1", 3, path="C:\\work\\src\\server.py"))
    assert summary == {"session": "s1", "revision": 3, "tool": "repo__edit", "file": "server.py", "title": "Fix it"}
    assert "secret" not in str(summary)
    assert pending_summary({"id": "s", "revision": 1, "pending": {"tool": "repo__shell",
                                                                   "arguments": {"command": "rm x"}}})["file"] == ""


def test_device_registrations_are_per_owner_and_capped(tmp_path):
    from voice_agent.domain import Conflict
    import pytest
    coordination = SessionStore(tmp_path / "s.db").coordination
    for n in range(10):
        coordination.subscribe("local", FCM + str(n))
    coordination.subscribe("local", FCM + "3")
    with pytest.raises(Conflict):
        coordination.subscribe("local", FCM + "extra")
    assert coordination.unsubscribe("other", FCM + "3") == 0
    assert coordination.unsubscribe("local", FCM + "3") == 1
    assert len(coordination.subscriptions("local")) == 9
