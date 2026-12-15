"""Transactional coordination shared by API replicas and workers on one workspace database."""
from time import time
from uuid import uuid4
from voice_agent.domain import Conflict


SCHEMA = """
CREATE TABLE IF NOT EXISTS workspace_binding (slot INTEGER PRIMARY KEY, identity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS device_cursors (
    owner TEXT, device TEXT, session TEXT, seq BIGINT, PRIMARY KEY(owner,device,session));
CREATE TABLE IF NOT EXISTS revoked_devices (owner TEXT, device TEXT, PRIMARY KEY(owner,device));
CREATE TABLE IF NOT EXISTS command_counts (
    owner TEXT, day BIGINT, total BIGINT, PRIMARY KEY(owner,day));
CREATE TABLE IF NOT EXISTS worker_claims (
    session TEXT PRIMARY KEY, token TEXT NOT NULL, expires DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS access_log (
    id TEXT PRIMARY KEY, owner TEXT, device TEXT, operation TEXT, recorded DOUBLE PRECISION);
CREATE TABLE IF NOT EXISTS quality_consent (
    owner TEXT PRIMARY KEY, revision BIGINT, enabled INTEGER);
CREATE TABLE IF NOT EXISTS quality_signals (
    session TEXT, seq BIGINT, owner TEXT, category TEXT, rating TEXT, verified INTEGER, failed INTEGER,
    PRIMARY KEY(session,seq));
CREATE TABLE IF NOT EXISTS quality_outcomes (
    session TEXT, seq BIGINT, owner TEXT, declined INTEGER, failed_last INTEGER, unverified INTEGER,
    tokens BIGINT, model_ms BIGINT, PRIMARY KEY(session,seq));
CREATE TABLE IF NOT EXISTS push_subscriptions (
    endpoint TEXT PRIMARY KEY, owner TEXT NOT NULL, created DOUBLE PRECISION);
CREATE TABLE IF NOT EXISTS push_alerts (
    session TEXT, revision BIGINT, sent DOUBLE PRECISION, PRIMARY KEY(session,revision));
"""
# Devices one owner may register for approval notifications.
PUSH_DEVICES = 10


class Coordination:
    """Bind a dedicated regional store, enforce workspace quotas, track device replay positions and keep the
    push addresses of devices that asked to be told about approvals, with the approvals already announced."""

    def __init__(self, store):
        self.store = store

    def bind(self, identity, limit, workspace_limit):
        with self.store._connection(write=True) as db:
            row = db.execute("SELECT identity FROM workspace_binding WHERE slot=1").fetchone()
            if row is None:
                if db.execute("SELECT 1 FROM sessions LIMIT 1").fetchone():
                    raise ValueError("Regional hosting needs a new, dedicated workspace database.")
                db.execute("INSERT INTO workspace_binding VALUES (1,?)", (identity,))
            elif row["identity"] != identity:
                raise ValueError("This database belongs to a different workspace or region.")
        self.store.command_limits = (limit, workspace_limit)
        self.store.fenced = True

    @staticmethod
    def count(db, owner, limits):
        day = int(time() // 86400)
        for name, limit in zip((owner, "*"), limits):
            row = db.execute("SELECT total FROM command_counts WHERE owner=? AND day=?", (name, day)).fetchone()
            if row and row["total"] >= limit:
                raise Conflict("Daily workspace or user command allowance reached.")
            db.execute("""INSERT INTO command_counts VALUES(?,?,1) ON CONFLICT(owner,day)
                          DO UPDATE SET total=command_counts.total+1""", (name, day))

    def authorize(self, owner, device, operation):
        with self.store._connection(write=bool(operation)) as db:
            if db.execute("SELECT 1 FROM revoked_devices WHERE owner=? AND device=?", (owner, device)).fetchone():
                return False
            if operation:
                db.execute("INSERT INTO access_log VALUES(?,?,?,?,?)", (uuid4().hex, owner, device, operation, time()))
            return True

    def revoke(self, owner, device):
        with self.store._connection(write=True) as db:
            db.execute("INSERT INTO revoked_devices VALUES(?,?) ON CONFLICT DO NOTHING", (owner, device))

    def consent(self, owner, enabled=None, revision=None):
        """Changes apply prospectively. Withdrawal purges this owner's contributions."""
        with self.store._connection(write=enabled is not None) as db:
            row = db.execute("SELECT * FROM quality_consent WHERE owner=?", (owner,)).fetchone()
            old, version = (bool(row["enabled"]), row["revision"]) if row else (False, 0)
            if enabled is not None and enabled != old:
                if version != revision:
                    raise Conflict("Refresh quality consent before changing it.")
                version += 1
                db.execute("""INSERT INTO quality_consent VALUES(?,?,?) ON CONFLICT(owner) DO UPDATE
                              SET revision=excluded.revision,enabled=excluded.enabled""", (owner, version, int(enabled)))
                if not enabled:
                    db.execute("DELETE FROM quality_signals WHERE owner=?", (owner,))
                    db.execute("DELETE FROM quality_outcomes WHERE owner=?", (owner,))
                old = enabled
            return {"enabled": old, "revision": version}

    @staticmethod
    def quality(db, owner, state):
        if not db.execute("SELECT 1 FROM quality_consent WHERE owner=? AND enabled=1", (owner,)).fetchone():
            return False
        result = state["learning_result"]
        facts = result["facts"]
        db.execute("INSERT INTO quality_signals VALUES(?,?,?,?,?,?,?)", (
            state["id"], state["sequence"], owner, result["reason"], result["rating"],
            int(facts["verified"]), int(facts["failures"] > 0)))
        # Objective outcomes from the journal, recorded under the same consent. Counters only.
        db.execute("INSERT INTO quality_outcomes VALUES(?,?,?,?,?,?,?,?)", (
            state["id"], state["sequence"], owner, int(facts.get("declined", 0)), int(bool(facts.get("failed_last"))),
            int(facts.get("unverified_edits", 0)), int(facts.get("tokens", 0)), int(facts.get("model_ms", 0))))
        return True

    def cursor(self, owner, device, session, sequence=None):
        with self.store._connection(write=sequence is not None) as db:
            current = self.store._load(db, owner, session)
            key = owner, device, session
            if sequence is not None:
                if not 0 <= sequence <= current["sequence"]:
                    raise Conflict("Acknowledgement outside the committed journal.")
                db.execute("""INSERT INTO device_cursors VALUES(?,?,?,?) ON CONFLICT(owner,device,session)
                              DO UPDATE SET seq=excluded.seq WHERE device_cursors.seq < excluded.seq""", (*key, sequence))
            row = db.execute("SELECT seq FROM device_cursors WHERE owner=? AND device=? AND session=?", key).fetchone()
            return row["seq"] if row else 0

    @staticmethod
    def now(db):
        # The database clock, not the individual worker's wall clock, decides ownership.
        import sqlite3
        sql = ("SELECT (julianday('now') - 2440587.5)*86400 AS t" if isinstance(db, sqlite3.Connection)
               else "SELECT EXTRACT(EPOCH FROM clock_timestamp()) AS t")
        return float(db.execute(sql).fetchone()["t"])

    def claim(self, seconds=60):
        with self.store._connection(write=True) as db:
            now = self.now(db)
            row = db.execute("""SELECT s.owner,s.state,s.id FROM sessions s
                JOIN activity a ON s.id=a.session LEFT JOIN worker_claims w ON s.id=w.session
                WHERE s.status IN ('queued','approved') AND (w.session IS NULL OR w.expires<=?)
                ORDER BY a.touched,s.id LIMIT 1""", (now,)).fetchone()
            if not row:
                return None
            import json
            token = uuid4().hex
            db.execute("""INSERT INTO worker_claims VALUES(?,?,?) ON CONFLICT(session)
                          DO UPDATE SET token=excluded.token,expires=excluded.expires""",
                       (row["id"], token, now + seconds))
            return (row["owner"], json.loads(row["state"])), token

    def owns(self, db, sid, token):
        return db.execute("SELECT 1 FROM worker_claims WHERE session=? AND token=? AND expires>?",
                          (sid, token, self.now(db))).fetchone() is not None

    def renew(self, tokens):
        with self.store._connection(write=True) as db:
            now = self.now(db)
            for sid, token in tokens:
                db.execute("UPDATE worker_claims SET expires=? WHERE session=? AND token=? AND expires>?",
                           (now + 60, sid, token, now))

    def release(self, sid, token):
        with self.store._connection(write=True) as db:
            db.execute("DELETE FROM worker_claims WHERE session=? AND token=?", (sid, token))

    def subscribe(self, owner, endpoint):
        """Register a device's push address for ``owner``; re-registering moves it to this owner."""
        with self.store._connection(write=True) as db:
            known = db.execute("SELECT owner FROM push_subscriptions WHERE endpoint=?", (endpoint,)).fetchone()
            if not known or known["owner"] != owner:
                count = db.execute("SELECT COUNT(*) AS n FROM push_subscriptions WHERE owner=?", (owner,)).fetchone()
                if count["n"] >= PUSH_DEVICES:
                    raise Conflict(f"At most {PUSH_DEVICES} devices may get notifications. Turn one off first.")
            db.execute("""INSERT INTO push_subscriptions VALUES(?,?,?) ON CONFLICT(endpoint)
                          DO UPDATE SET owner=excluded.owner, created=excluded.created""", (endpoint, owner, time()))

    def unsubscribe(self, owner, endpoint=None):
        """Forget one of ``owner``'s push addresses, or all of them; returns how many were removed."""
        with self.store._connection(write=True) as db:
            if endpoint is None:
                return db.execute("DELETE FROM push_subscriptions WHERE owner=?", (owner,)).rowcount
            return db.execute("DELETE FROM push_subscriptions WHERE owner=? AND endpoint=?", (owner, endpoint)).rowcount

    def subscriptions(self, owner):
        with self.store._connection() as db:
            rows = db.execute("SELECT endpoint FROM push_subscriptions WHERE owner=? ORDER BY created", (owner,))
            return [row["endpoint"] for row in rows]

    def forget_endpoint(self, endpoint):
        """Drop an address the push service reports as gone."""
        with self.store._connection(write=True) as db:
            db.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (endpoint,))

    def claim_alert(self, session, revision):
        """Record that the approval at (session, revision) is being announced; False if it already was."""
        with self.store._connection(write=True) as db:
            if db.execute("SELECT 1 FROM push_alerts WHERE session=? AND revision=?", (session, revision)).fetchone():
                return False
            db.execute("INSERT INTO push_alerts VALUES(?,?,?)", (session, revision, time()))
            return True
