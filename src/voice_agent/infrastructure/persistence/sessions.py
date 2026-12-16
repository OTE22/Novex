"""Local transactional session store, command receipts and event journal."""
from contextlib import contextmanager, nullcontext
from threading import Lock
import json
import logging
import time
import sqlite3
import weakref
import base64
import zlib
from uuid import uuid4

from voice_agent.domain import Conflict, Missing
from voice_agent.domain.events import session_event
from voice_agent.infrastructure.persistence.storage import connection
from voice_agent.infrastructure.persistence.migrations import migrate, status as schema_status
from voice_agent.infrastructure.persistence.coordination import Coordination, SCHEMA
from voice_agent.infrastructure.feedback import SCHEMA as FEEDBACK_SCHEMA, withdraw


def pack_snapshot(value):
    """Compress larger journal snapshots independently, preserving direct, bounded replay."""
    if len(value) < 1024:
        return value
    packed = "z1:" + base64.b64encode(zlib.compress(value.encode(), 1)).decode()
    return packed if len(packed) < len(value) else value


def unpack_snapshot(value):
    """Accept both legacy JSON and versioned compressed snapshots."""
    if value.startswith("z1:"):
        return zlib.decompress(base64.b64decode(value[3:], validate=True)).decode()
    return value


class SessionStore:
    """Serialize commands and commit snapshots, scoped learning records, events and receipts together."""

    def __init__(self, path, *, workspace=None):
        self.path = path
        self.coordination = Coordination(self)
        self.command_limits = None
        # Fenced stores accept a worker's step only while its expiring claim is current.
        self.fenced = False
        self.feedback = None
        self.on_command_committed = None
        self._writer = Lock()
        self._sqlite = None
        if not str(path).startswith(("postgres://", "postgresql://")):
            self._sqlite = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
            self._sqlite.row_factory = sqlite3.Row
            self._sqlite.execute("PRAGMA journal_mode=WAL")
            weakref.finalize(self, self._sqlite.close)
        with self._connection(write=True) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, owner TEXT NOT NULL, status TEXT NOT NULL, state TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS dispatch_queue ON sessions(status);
                CREATE TABLE IF NOT EXISTS artifacts (
                    session TEXT, id TEXT, name TEXT, content TEXT, PRIMARY KEY(session,id));
                CREATE TABLE IF NOT EXISTS model_continuations (
                    session TEXT, id TEXT, content TEXT NOT NULL, PRIMARY KEY(session,id));
                CREATE TABLE IF NOT EXISTS activity (session TEXT PRIMARY KEY, touched REAL);
                CREATE TABLE IF NOT EXISTS deliveries (
                    platform TEXT, sender TEXT, session TEXT, seq INTEGER, PRIMARY KEY(platform,sender,session));
                CREATE TABLE IF NOT EXISTS delivery_attempts (
                    platform TEXT, sender TEXT, session TEXT, seq INTEGER, attempt TEXT UNIQUE,
                    PRIMARY KEY(platform,sender,session));
                CREATE TABLE IF NOT EXISTS delivery_resolutions (
                    attempt TEXT PRIMARY KEY, session TEXT, seq INTEGER, outcome TEXT, resolved DOUBLE PRECISION);
                CREATE TABLE IF NOT EXISTS memory (
                    owner TEXT, label TEXT, value TEXT, PRIMARY KEY(owner,label));
                CREATE TABLE IF NOT EXISTS events (
                    session TEXT, seq INTEGER, kind TEXT, state TEXT, PRIMARY KEY(session,seq));
                CREATE TABLE IF NOT EXISTS receipts (
                    owner TEXT, key TEXT, request TEXT, response TEXT, PRIMARY KEY(owner,key));
                CREATE TABLE IF NOT EXISTS learning_items (
                    owner TEXT, scope TEXT, id TEXT, session TEXT, status TEXT, version BIGINT, data TEXT,
                    PRIMARY KEY(owner,scope,id));
                CREATE INDEX IF NOT EXISTS learning_lookup ON learning_items(owner,scope,status,version);
                CREATE INDEX IF NOT EXISTS learning_source ON learning_items(session);
                CREATE TABLE IF NOT EXISTS eval_cases (
                    owner TEXT, id TEXT, created DOUBLE PRECISION, data TEXT, result TEXT, PRIMARY KEY(owner,id));
            """)
            db.executescript(SCHEMA)
            db.executescript(FEEDBACK_SCHEMA)
            migrate(db)
            if workspace is None and db.execute("SELECT 1 FROM workspace_binding").fetchone():
                raise ValueError("This is a regional workspace database.")
        if workspace:
            self.coordination.bind(*workspace)

    @contextmanager
    def _connection(self, *, write=False):
        # Queue local writers once, rather than repeatedly contending on a file lock.
        with self._writer if write else nullcontext():
            if write and self._sqlite is not None:
                self._sqlite.execute("BEGIN IMMEDIATE")
                try:
                    yield self._sqlite
                    self._sqlite.commit()
                except BaseException:
                    self._sqlite.rollback()
                    raise
            else:
                with connection(self.path, write=write) as db:
                    yield db

    def ping(self):
        with self._connection() as db:
            db.execute("SELECT 1").fetchone()

    def schema(self):
        """The applied and latest schema versions of this database."""
        with self._connection() as db:
            return schema_status(db)

    def close(self):
        with self._writer:
            if self._sqlite:
                self._sqlite.close()
                self._sqlite = None

    @staticmethod
    def _load(db, owner, sid):
        row = db.execute("SELECT state FROM sessions WHERE id=? AND owner=?", (sid, owner)).fetchone()
        if not row:
            raise Missing("Session not found.")
        return json.loads(row["state"])

    @staticmethod
    def _save(db, owner, state, kind):
        db.execute("INSERT INTO activity VALUES (?,?) ON CONFLICT(session) DO UPDATE SET touched=excluded.touched",
                   (state["id"], time.time()))
        state["sequence"] += 1
        value = json.dumps(state)
        db.execute("""INSERT INTO sessions VALUES (?,?,?,?) ON CONFLICT(id)
            DO UPDATE SET status=excluded.status, state=excluded.state""",
            (state["id"], owner, state["status"], value))
        db.execute("INSERT INTO events VALUES (?,?,?,?)", (state["id"], state["sequence"], kind, pack_snapshot(value)))

    @staticmethod
    def _learning_rows(db, owner, scope, active=False):
        rows = db.execute("""SELECT data FROM learning_items WHERE owner=? AND scope=? AND status='active'
                           ORDER BY version DESC""", (owner, scope)).fetchall()
        if not active:
            for clause, limit in (("('draft','tested')", 32), ("('rating')", 50),
                                  ("('rejected','rolled_back')", 30)):
                rows += db.execute(f"""SELECT data FROM learning_items WHERE owner=? AND scope=?
                                    AND status IN {clause} ORDER BY version DESC LIMIT ?""",
                                   (owner, scope, limit)).fetchall()
        return [json.loads(r["data"]) for r in rows]

    def learning_items(self, owner, scope, *, active=False):
        """Read bounded feedback or just the active guidance for one owner and project."""
        with self._connection() as db:
            return self._learning_rows(db, owner, scope, active)

    def command(self, owner, session_id, key, request, transition, *, learning_scope=None, artifacts=()):
        if not isinstance(key, str) or not key.strip() or len(key) > 128:
            raise ValueError("Supply a command ID of 1 to 128 characters.")
        signature = json.dumps(request)
        with self._connection(write=True) as db:
            row = db.execute("SELECT request,response FROM receipts WHERE owner=? AND key=?", (owner, key)).fetchone()
            if row:
                if row["request"] != signature:
                    raise Conflict("Command ID reused for a different request.")
                return json.loads(unpack_snapshot(row["response"]))
            before = self._load(db, owner, session_id) if session_id else None
            if self.command_limits and request[0] in {"start", "turn", "compact", "fork", "plan"}:
                self.coordination.count(db, owner, self.command_limits)
            if learning_scope is None:
                state, kind = transition(before)
            else:
                items = self._learning_rows(db, owner, learning_scope)
                state, kind, changes = transition(before, items)
                for item in changes:
                    # Approved guidance contains only a catalogue key and synthetic checks.
                    # Disconnect it from session retention when the operator publishes it.
                    source = None if item["status"] in {"active", "rolled_back"} else item["session"]
                    db.execute("""INSERT INTO learning_items VALUES (?,?,?,?,?,?,?)
                        ON CONFLICT(owner,scope,id) DO UPDATE SET status=excluded.status,
                        session=excluded.session, version=excluded.version, data=excluded.data""",
                        (owner, learning_scope, item["id"], source, item["status"], item["version"], json.dumps(item)))
            self._save(db, owner, state, kind)
            for artifact, name, encoded in artifacts:
                db.execute("INSERT INTO artifacts VALUES(?,?,?,?)", (state["id"], artifact, name, encoded))
            share_rating = kind == "session_rated" and self.coordination.quality(db, owner, state)
            if self.feedback and owner == "local" and kind == "session_rated":
                self.feedback.record(db, state)
            if kind == "session_forked":
                db.execute("""INSERT INTO model_continuations(session,id,content)
                    SELECT ?,id,content FROM model_continuations WHERE session=?""", (state["id"], session_id))
            db.execute("INSERT INTO receipts VALUES (?,?,?,?)", (owner, key, signature, pack_snapshot(json.dumps(state))))
        if self.on_command_committed and (not self.command_limits or kind != "session_rated" or share_rating):
            try:
                self.on_command_committed(state, kind)
            except Exception as exc:
                logging.getLogger(__name__).warning("Command telemetry failed (%s)", type(exc).__name__)
        return state

    def save_case(self, owner, case):
        """Keep a test case the owner saved from a turn; saving the same turn again replaces it."""
        with self._connection(write=True) as db:
            db.execute("""INSERT INTO eval_cases VALUES(?,?,?,?,NULL) ON CONFLICT(owner,id)
                          DO UPDATE SET data=excluded.data""", (owner, case["id"], time.time(), json.dumps(case)))

    def eval_cases(self, owner):
        """The owner's saved cases, oldest first, each with its latest run result (or None)."""
        with self._connection() as db:
            rows = db.execute("SELECT data,result FROM eval_cases WHERE owner=? ORDER BY created,id", (owner,))
            return [{"case": json.loads(row["data"]), "result": json.loads(row["result"]) if row["result"] else None}
                    for row in rows]

    def remove_case(self, owner, case_id):
        with self._connection(write=True) as db:
            return db.execute("DELETE FROM eval_cases WHERE owner=? AND id=?", (owner, case_id)).rowcount

    def record_case_result(self, owner, case_id, result):
        with self._connection(write=True) as db:
            db.execute("UPDATE eval_cases SET result=? WHERE owner=? AND id=?", (json.dumps(result), owner, case_id))

    def awaiting_approvals(self, owner=None):
        """Sessions stopped for approval, as (owner, state) pairs; one owner's only when ``owner`` is given."""
        sql, args = "SELECT owner,state FROM sessions WHERE status='awaiting_approval'", ()
        if owner is not None:
            sql, args = sql + " AND owner=?", (owner,)
        with self._connection() as db:
            return [(row["owner"], json.loads(row["state"])) for row in db.execute(sql + " ORDER BY id", args)]

    def get(self, owner, sid):
        with self._connection() as db:
            return self._load(db, owner, sid)

    def delete_session(self, owner, sid, revision, key):
        """Erase an idle, unlinked conversation while reserving its old command IDs."""
        if not isinstance(key, str) or not key.strip() or len(key) > 128:
            raise ValueError("Supply a command ID of 1 to 128 characters.")
        signature = json.dumps(["delete", sid, revision])
        with self._connection(write=True) as db:
            row = db.execute("SELECT request,response FROM receipts WHERE owner=? AND key=?", (owner, key)).fetchone()
            if row:
                if row["request"] != signature:
                    raise Conflict("Command ID reused for a different request.")
                return json.loads(unpack_snapshot(row["response"]))
            state = self._load(db, owner, sid)
            if state["revision"] != revision or state["status"] not in {"ready", "done", "failed", "cancelled", "ended"}:
                raise Conflict("Review the current revision and resolve any pending operation first.")
            if db.execute("SELECT 1 FROM deliveries WHERE session=?", (sid,)).fetchone():
                raise Conflict("A channel delivery record still refers to this session.")
            siblings = db.execute("SELECT state FROM sessions WHERE owner=?", (owner,))
            if any(json.loads(row["state"]).get("forked_from") == sid for row in siblings):
                raise Conflict("Delete descendant sessions first.")
            receipt = {"id": sid, "status": "deleted", "revision": revision + 1}
            encoded = json.dumps(receipt)
            rows = db.execute("SELECT key,response FROM receipts WHERE owner=?", (owner,)).fetchall()
            for row in rows:
                if json.loads(unpack_snapshot(row["response"]))["id"] == sid:
                    db.execute("UPDATE receipts SET request='purged', response=? WHERE owner=? AND key=?",
                               (encoded, owner, row["key"]))
            for table in ("events", "artifacts", "activity", "model_continuations", "learning_items",
                          "device_cursors", "worker_claims", "quality_signals", "quality_outcomes", "push_alerts"):
                db.execute(f"DELETE FROM {table} WHERE session=?", (sid,))
            withdraw(db, session=sid)
            db.execute("DELETE FROM sessions WHERE id=? AND owner=?", (sid, owner))
            db.execute("INSERT INTO receipts VALUES (?,?,?,?)", (owner, key, signature, encoded))
            return receipt

    def sessions(self, owner):
        with self._connection() as db:
            return [json.loads(r["state"]) for r in db.execute(
                "SELECT state FROM sessions LEFT JOIN activity ON id=session WHERE owner=? ORDER BY touched DESC", (owner,))]

    def events(self, owner, sid, after):
        with self._connection() as db:
            self._load(db, owner, sid)
            rows = db.execute("SELECT * FROM events WHERE session=? AND seq>? ORDER BY seq LIMIT 200", (sid, after))
            return [session_event({**dict(row), "state": unpack_snapshot(row["state"])}) for row in rows]

    def next_job(self, excluded=()):
        sql = "SELECT owner,state FROM sessions WHERE status IN ('queued','approved') ORDER BY id"
        with self._connection() as db:
            for row in db.execute(sql):
                state = json.loads(row["state"])
                if (state["id"], state["revision"]) not in excluded:
                    return row["owner"], state
        return None

    def model_continuations(self, owner, sid, ids):
        if not ids:
            return {}
        with self._connection() as db:
            placeholders = ",".join("?" for _ in ids)
            rows = db.execute(f"""SELECT c.id,c.content FROM model_continuations c
                JOIN sessions s ON s.id=c.session WHERE s.owner=? AND c.session=? AND c.id IN ({placeholders})""",
                              (owner, sid, *ids))
            return {row["id"]: json.loads(row["content"]) for row in rows}

    def advance(self, owner, state, expected_sequence, kind, artifacts=(), *, continuation=None, lease=None):
        with self._connection(write=True) as db:
            if self.fenced and not self.coordination.owns(db, state["id"], lease):
                return False
            current = self._load(db, owner, state["id"])
            if current["sequence"] != expected_sequence:
                return False
            if continuation is not None:
                # (tool call id, the provider's continuation for that call)
                call_id, value = continuation
                db.execute("INSERT INTO model_continuations VALUES(?,?,?)", (state["id"], call_id, json.dumps(value)))
            for key, name, encoded in artifacts:
                db.execute("INSERT INTO artifacts VALUES(?,?,?,?)", (state["id"], key, name, encoded))
            self._save(db, owner, state, kind)
            return True

    def recover(self):
        # A peer worker may be executing the action. Only recover after its claim expires.
        recovered = []
        with self._connection(write=True) as db:
            rows = db.execute("SELECT owner,state FROM sessions WHERE status='executing'").fetchall()
            for row in rows:
                state = json.loads(row["state"])
                if self.fenced and db.execute(
                        "SELECT 1 FROM worker_claims WHERE session=? AND expires>?",
                        (state["id"], self.coordination.now(db))).fetchone():
                    continue
                pending = state["pending"]
                if pending["tool"] == "repo__verify" and pending["policy"] == "read":
                    # An older version treated verification as a read. Never replay it without review.
                    state.update(status="uncertain", message="Check the previous Docker run before retrying.")
                elif pending["policy"] == "read":
                    if pending["tool"] == "delegate_research":
                        # Restart the interrupted delegation with a clean board. Preserve previous teams,
                        # already charged usage and the immutable journal of the interrupted attempt.
                        call_id = pending["id"]
                        for key, helper in list(state.get("helpers", {}).items()):
                            if helper.get("call") == call_id:
                                del state["helpers"][key]
                                state.get("children", {}).pop(key, None)
                        state["findings"] = [item for item in state.get("findings", []) if item["call"] != call_id]
                    state.update(status="approved", message="Retrying interrupted read.")
                else:
                    state.update(status="uncertain", message="Check the external outcome before retrying.")
                if state["status"] == "uncertain":
                    state.pop("tool_batch", None)
                    state["revision"] += 1
                self._save(db, row["owner"], state, state["status"])
                recovered.append(state)
        if self.on_command_committed:
            for state in recovered:
                try:
                    self.on_command_committed(state, "uncertain" if state["status"] == "uncertain" else "read_recovered")
                except Exception as exc:
                    logging.getLogger(__name__).warning("Recovery telemetry failed (%s)", type(exc).__name__)

    def notes(self, owner):
        with self._connection() as db:
            return {r["label"]: r["value"] for r in db.execute("SELECT label,value FROM memory WHERE owner=? ORDER BY label", (owner,))}

    def note(self, owner, label, value):
        if not label.strip() or len(label) > 80 or (value is not None and len(value) > 512):
            raise ValueError("Use a label of 1 to 80 characters and a value up to 512 characters.")
        with self._connection(write=True) as db:
            if value is None:
                db.execute("DELETE FROM memory WHERE owner=? AND label=?", (owner, label))
            else:
                if db.execute("SELECT count(*) AS total FROM memory WHERE owner=? AND label<>?", (owner, label)).fetchone()["total"] >= 16:
                    raise ValueError("Memory limit of 16 preferences reached.")
                db.execute("INSERT INTO memory VALUES(?,?,?) ON CONFLICT(owner,label) DO UPDATE SET value=excluded.value",
                           (owner, label, value))

    def received(self, owner, key):
        with self._connection() as db:
            return db.execute("SELECT 1 FROM receipts WHERE owner=? AND key=?", (owner, key)).fetchone() is not None

    def link_cursor(self, platform, sender, session, seq, advance=False):
        with self._connection(write=True) as db:
            key = (platform, sender, session)
            db.execute("INSERT INTO deliveries VALUES(?,?,?,?) ON CONFLICT DO NOTHING", (*key, seq))
            if advance:
                db.execute("UPDATE deliveries SET seq=? WHERE seq<? AND platform=? AND sender=? AND session=?", (seq, seq, *key))
            return db.execute("SELECT seq FROM deliveries WHERE platform=? AND sender=? AND session=?", key).fetchone()["seq"]

    def reserve_delivery(self, platform, sender, session, seq):
        """Before contacting a provider, claim only the next unacknowledged event."""
        with self._connection(write=True) as db:
            key = (platform, sender, session)
            cursor = db.execute("SELECT seq FROM deliveries WHERE platform=? AND sender=? AND session=?", key).fetchone()
            if not cursor or cursor["seq"] + 1 != seq:
                return None
            attempt = uuid4().hex
            inserted = db.execute("INSERT INTO delivery_attempts VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
                                  (*key, seq, attempt))
            return attempt if inserted.rowcount else None

    def pending_deliveries(self):
        with self._connection() as db:
            return [dict(row) for row in db.execute("SELECT platform,session,seq,attempt FROM delivery_attempts")]

    def finish_delivery(self, attempt, outcome, *, reviewed=False):
        """Advance the cursor atomically or explicitly release a rejected send for retry."""
        if outcome not in {"delivered", "retry"}:
            raise ValueError("Choose delivered or retry.")
        with self._connection(write=True) as db:
            row = db.execute("SELECT * FROM delivery_attempts WHERE attempt=?", (attempt,)).fetchone()
            if not row:
                old = db.execute("SELECT outcome FROM delivery_resolutions WHERE attempt=?", (attempt,)).fetchone()
                if reviewed and old and old["outcome"] == outcome:
                    return
                raise Conflict("Delivery changed. Review pending deliveries.")
            if outcome == "delivered":
                result = db.execute("""UPDATE deliveries SET seq=? WHERE platform=? AND sender=? AND session=?
                                    AND seq=?""", (row["seq"], row["platform"], row["sender"],
                                                  row["session"], row["seq"] - 1))
                if not result.rowcount:
                    raise Conflict("Delivery cursor changed.")
            if reviewed:
                db.execute("INSERT INTO delivery_resolutions VALUES (?,?,?,?,?)",
                           (attempt, row["session"], row["seq"], outcome, time.time()))
            db.execute("DELETE FROM delivery_attempts WHERE attempt=?", (attempt,))

    def expire(self, days):
        cutoff = time.time() - days * 86400
        with self._connection(write=True) as db:
            db.execute("DELETE FROM access_log WHERE recorded<?", (cutoff,))
            db.execute("DELETE FROM command_counts WHERE day<?", (int(cutoff // 86400),))
            rows = db.execute("""SELECT id FROM sessions JOIN activity ON session=id WHERE touched<?
                              AND id NOT IN (SELECT session FROM deliveries) AND status IN ('ready','done','cancelled','failed','ended','awaiting_approval')""", (cutoff,)).fetchall()
            expired = {r["id"] for r in rows}
            if not expired:
                return
            receipts = db.execute("SELECT owner,key,response FROM receipts").fetchall()
            for receipt in receipts:
                if json.loads(unpack_snapshot(receipt["response"]))["id"] in expired:
                    db.execute("DELETE FROM receipts WHERE owner=? AND key=?", (receipt["owner"], receipt["key"]))
            for sid in expired:
                withdraw(db, session=sid)
                for table in ("deliveries", "events", "activity", "artifacts", "model_continuations", "learning_items",
                              "device_cursors", "worker_claims", "quality_signals", "quality_outcomes", "push_alerts"):
                    db.execute(f"DELETE FROM {table} WHERE session=?", (sid,))
                db.execute("DELETE FROM sessions WHERE id=?", (sid,))
        return expired

    def artifact(self, owner, sid, key):
        with self._connection() as db:
            self._load(db, owner, sid)
            row = db.execute("SELECT name,content FROM artifacts WHERE session=? AND id=?", (sid,key)).fetchone()
            if row is None:
                raise Missing("Artifact not found.")
            return row["name"], row["content"]

    def counts(self, owner):
        with self._connection() as db:
            return {r["status"]:r["total"] for r in db.execute(
                "SELECT status,count(*) AS total FROM sessions WHERE owner=? GROUP BY status", (owner,))}
